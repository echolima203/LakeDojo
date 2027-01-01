"""Dashboards: queries shown as numbers, charts and tables.

Sharing a dashboard doesn't share its tables: everyone needs their own access to them, unless the
owner chose otherwise (see dashboard_sharing.py). That is checked each time, also when the answer was
saved before.
"""

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

from . import dashboard_sharing
from .api import Db, SignedIn, User
from .connections import remotes_for
from .dashboard_content import Dashboard
from .lake import LakeError
from .statement import understand
from .workspace import Values, check_rights, find_item, run_and_record

router = APIRouter(prefix="/api/dashboards")

KEEP_MINUTES = 60
MAX_SAVED = 2_000_000
# Dashboards run many queries at once. This leaves room for people who are writing their own.
places = threading.BoundedSemaphore(4)
WAIT_SECONDS = 60


class Wanted(BaseModel):
    widget: Annotated[str, StringConstraints(max_length=40)] = ""
    filter: Annotated[str, StringConstraints(max_length=41)] = ""
    """Its choices."""
    values: Values = {}
    refresh: bool = False


@router.post("/{item_id}/results")
def show_result(item_id: int, wanted: Wanted, user: SignedIn, request: Request):
    state = request.app.state
    dashboard = load(state, user, item_id)
    queries = {widget.id: widget.sql for widget in dashboard.widgets} if wanted.widget else {}
    if wanted.filter:
        queries = {one.name: one.sql for one in dashboard.filters}
    sql = queries.get(wanted.widget or wanted.filter)
    if sql is None:
        raise HTTPException(404, "This isn't on the dashboard any more. Reload the page.")
    return answer(state, user, item_id, sql, wanted.values, wanted.refresh)


def load(state, user: dict, item_id: int) -> Dashboard:
    with state.pool.connection() as db:
        find_item(db, user, item_id, "read", kind="dashboard")
        saved = db.execute("SELECT content FROM items WHERE id = %s", [item_id]).fetchone()
    return Dashboard.model_validate_json(saved["content"])


def answer(state, user: dict, item_id: int, sql: str, given: Values, refresh: bool) -> dict:
    """What a query of this dashboard gives this person. They may open the dashboard, and `sql` is in it."""
    with state.pool.connection() as db:
        user = dashboard_sharing.reader(db, user, item_id, sql)
    try:
        statement = understand(sql)
        if statement.kind != "select":
            raise LakeError("A dashboard can only read. Use a SELECT.")
        check_rights(state, user, statement)
        remotes_for(state, user, statement)
    except LakeError as problem:
        return _failed(str(problem))
    except HTTPException as problem:
        return _failed(problem.detail)

    values = {name: given.get(name) for name in sorted(statement.params)}
    # What information_schema says is different for each person.
    whose = [user["id"]] if statement.information else []
    key = hashlib.sha256(json.dumps([sql, values, *whose]).encode()).hexdigest()
    if not refresh and (found := _saved(state, item_id, key)):
        return found
    if not places.acquire(timeout=WAIT_SECONDS):
        return _failed("LakeDojo is busy. Refresh in a moment.")
    try:
        # Someone else may have asked for the same while this one waited.
        if not refresh and (found := _saved(state, item_id, key)):
            return found
        run = run_and_record(
            state, user, uuid.uuid4(), sql, item_id, for_job=True, values=values, source="dashboard"
        )
    finally:
        places.release()
    if run["status"] != "done":
        return _failed(run["error"] or "This was stopped.")
    result = {"status": "done", "error": None, **{key: run[key] for key in ("columns", "rows", "more")}}
    if len(json.dumps(result)) <= MAX_SAVED:
        with state.pool.connection() as db:
            db.execute(
                "DELETE FROM dashboard_results WHERE saved_at < now() - make_interval(mins => %s)",
                [KEEP_MINUTES],
            )
            db.execute(
                """INSERT INTO dashboard_results (item_id, key, result)
                   SELECT id, %s, %s FROM items WHERE id = %s
                   ON CONFLICT (item_id, key) DO UPDATE SET result = excluded.result, saved_at = now()""",
                [key, Jsonb(result), item_id],
            )
    return result | {"saved_at": datetime.now(UTC)}


def _failed(error: str) -> dict:
    return {"status": "failed", "error": error, "columns": [], "rows": [], "more": False, "saved_at": None}


def _saved(state, item_id: int, key: str) -> dict | None:
    with state.pool.connection() as db:
        found = db.execute(
            """SELECT result, saved_at FROM dashboard_results
               WHERE item_id = %s AND key = %s AND saved_at > now() - make_interval(mins => %s)""",
            [item_id, key, KEEP_MINUTES],
        ).fetchone()
    return found and found["result"] | {"saved_at": found["saved_at"]}


# Whose access counts


class Sharing(BaseModel):
    on: bool
    """People see it with the owner's access to tables."""
    version: int | None = None
    """What the owner looked at. Somebody can have changed the SQL since."""


@router.get("/{item_id}/sharing")
def show_sharing(item_id: int, user: User, db: Db):
    item = find_item(db, user, item_id, "read", kind="dashboard")
    known = dashboard_sharing.approved(db, item_id)
    content = db.execute("SELECT content FROM items WHERE id = %s", [item_id]).fetchone()["content"]
    texts = dashboard_sharing.queries(Dashboard.model_validate_json(content))
    return {
        "on": known is not None,
        "owner": item["owner"],
        "waiting": [name for text, name in texts.items() if known is not None and text not in known],
    }


@router.put("/{item_id}/sharing", status_code=204)
def change_sharing(item_id: int, new: Sharing, user: User, db: Db):
    """Only for the owner. Switching it on approves all SQL that is in the dashboard now."""
    find_item(db, user, item_id, "manage", "FOR UPDATE OF i", kind="dashboard")
    item = db.execute("SELECT owner_id, version, content FROM items WHERE id = %s", [item_id]).fetchone()
    if item["owner_id"] != user["id"]:
        raise HTTPException(403, "Only the owner can choose this, because it is about their access.")
    if new.on and new.version not in (None, item["version"]):
        raise HTTPException(409, "The dashboard was changed in the meantime. Reload the page and look again.")
    db.execute("DELETE FROM dashboard_sharing WHERE item_id = %s", [item_id])
    if new.on:
        texts = dashboard_sharing.queries(Dashboard.model_validate_json(item["content"]))
        db.execute(
            "INSERT INTO dashboard_sharing (item_id, owner_id, approved) VALUES (%s, %s, %s)",
            [item_id, user["id"], sorted(texts)],
        )
