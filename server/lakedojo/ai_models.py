"""The AI models that an admin lets people use in SQL and Python, with ai_query."""

from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from .ai_ask import AiModel, check, sent_to
from .api import Admin, Db, User
from .claude import MODELS, ShifuError, check_key
from .lake import LakeError

router = APIRouter(prefix="/api/ai-models")


def open_models(db: psycopg.Connection, vault) -> dict[str, AiModel]:
    return {
        row["name"]: AiModel(
            row["id"],
            row["service"],
            row["model"],
            row["address"],
            vault.unlock(row["key"]) if row["key"] else None,
        )
        for row in db.execute("SELECT * FROM ai_models").fetchall()
    }


def read_limits(db: psycopg.Connection) -> dict:
    return db.execute("SELECT ask_above, at_most FROM ai_settings").fetchone()


def for_shifu(db: psycopg.Connection) -> str:
    names = [row["name"] for row in db.execute("SELECT name FROM ai_models ORDER BY name").fetchall()]
    if not names:
        return "ai_query doesn't work yet: an admin first has to add a model on the page AI models."
    return f"The models for ai_query are: {', '.join(names)}."


Text = StringConstraints(strip_whitespace=True, min_length=1, max_length=200)


class NewModel(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][\w.:/-]{0,99}$")]
    service: Literal["claude", "other"]
    address: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, max_length=500, pattern=r"^https?://[^\s/?#@]+[^\s?#@]*$"
            ),
        ]
        | None
    ) = None
    model: Annotated[str, Text]
    key: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    """Left out to use the one that LakeDojo already has for this address."""


class Limits(BaseModel):
    ask_above: Annotated[int, Field(ge=0, le=1_000_000)]
    at_most: Annotated[int, Field(ge=1, le=1_000_000)]


@router.get("")
def list_models(_: User, db: Db):
    """For everyone: the names, and who gets the questions."""
    rows = db.execute("SELECT name, service, address, model FROM ai_models ORDER BY name").fetchall()
    models = [
        {"name": row["name"], "model": _label(row), "sent_to": sent_to(row["service"], row["address"])}
        for row in rows
    ]
    return {"models": models, **read_limits(db)}


def _label(row: dict) -> str:
    return MODELS.get(row["model"], row["model"])


@router.get("/settings")
def show_settings(_: Admin, db: Db):
    models = db.execute(
        "SELECT id, name, service, address, model, key IS NOT NULL AS has_key FROM ai_models ORDER BY name"
    ).fetchall()
    shifu = db.execute("SELECT * FROM shifu_settings").fetchone() or {}
    claude = shifu.get("service") == "claude"
    own = None
    if shifu.get("claude_key" if claude else "other_address"):
        own = {
            "service": shifu["service"],
            "address": None if claude else shifu["other_address"],
            "model": shifu["model" if claude else "other_model"],
        }
        if any(all(one[name] == value for name, value in own.items()) for one in models):
            own = None
    has_claude = bool(shifu.get("claude_key")) or any(m["service"] == "claude" for m in models)
    return {
        "models": models,
        "claude_models": MODELS,
        "has_claude_key": has_claude,
        "shifu": own,
        **read_limits(db),
    }


@router.put("/limits", status_code=204)
def change_limits(new: Limits, _: Admin, db: Db):
    if new.ask_above > new.at_most:
        raise HTTPException(422, "The number without asking can't be higher than the most at a time.")
    db.execute("UPDATE ai_settings SET ask_above = %s, at_most = %s", [new.ask_above, new.at_most])


@router.post("", status_code=201)
def add_model(new: NewModel, _: Admin, request: Request):
    return _save(new, request, None)


@router.put("/{model_id}")
def change_model(model_id: int, new: NewModel, _: Admin, request: Request):
    return _save(new, request, model_id)


@router.delete("/{model_id}", status_code=204)
def remove_model(model_id: int, _: Admin, db: Db):
    db.execute("DELETE FROM ai_models WHERE id = %s", [model_id])


def _save(new: NewModel, request: Request, model_id: int | None) -> dict:
    state = request.app.state
    claude = new.service == "claude"
    if claude and new.model not in MODELS:
        raise HTTPException(422, "LakeDojo doesn't know this Claude model.")
    if not claude and not new.address:
        raise HTTPException(422, "Enter the address.")
    address = None if claude else new.address
    try:
        if new.key:
            locked = state.vault.lock(new.key)
        else:
            with state.pool.connection() as db:
                locked = _known_key(db, address)
        key = state.vault.unlock(locked) if locked else None
        if claude:
            if not key:
                raise HTTPException(422, "Enter a Claude API key.")
            check_key(key, new.model)
        else:
            check(AiModel(0, new.service, new.model, address, key))
    except (ShifuError, LakeError) as problem:
        raise HTTPException(422, str(problem)) from None
    row = {"name": new.name, "service": new.service, "address": address, "model": new.model, "key": locked}
    try:
        with state.pool.connection() as db:
            if model_id is None:
                saved = db.execute(
                    """INSERT INTO ai_models (name, service, address, model, key)
                       VALUES (%(name)s, %(service)s, %(address)s, %(model)s, %(key)s) RETURNING id""",
                    row,
                ).fetchone()
            else:
                saved = db.execute(
                    """UPDATE ai_models SET name = %(name)s, service = %(service)s, address = %(address)s,
                           model = %(model)s, key = %(key)s WHERE id = %(id)s RETURNING id""",
                    row | {"id": model_id},
                ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, f"There is already a model called {new.name}.") from None
    if not saved:
        raise HTTPException(404, "This model is not there any more.")
    return saved


def _known_key(db: psycopg.Connection, address: str | None) -> bytes | None:
    """A key only ever goes to the address that it was entered for."""
    if address is None:
        found = db.execute(
            """SELECT key FROM ai_models WHERE service = 'claude'
               UNION ALL SELECT claude_key FROM shifu_settings WHERE claude_key IS NOT NULL LIMIT 1"""
        ).fetchone()
    else:
        found = db.execute(
            """SELECT key FROM ai_models WHERE address = %(address)s AND key IS NOT NULL
               UNION ALL SELECT other_key FROM shifu_settings
               WHERE other_address = %(address)s AND other_key IS NOT NULL LIMIT 1""",
            {"address": address},
        ).fetchone()
    return found and found["key"]
