"""Instructions and skills: what people here teach Shifu.

Both are only text for the model. What Shifu may read and do is checked in shifu.py, whatever
they say.
"""

from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StringConstraints

from .api import Db, User

router = APIRouter(prefix="/api/shifu")

MAX_SKILLS = 100
"""For everyone together, and for each person."""

# Someone's own skill comes before one for everyone with the same name.
MINE_OR_SHARED = "FROM shifu_skills WHERE user_id = %s OR user_id IS NULL ORDER BY lower(name), user_id"


class Instructions(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=5_000)]
    for_everyone: bool = False


class Skill(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    steps: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]
    for_everyone: bool = False


def _owner(user: dict, for_everyone: bool) -> int | None:
    if for_everyone and user["role"] != "admin":
        raise HTTPException(403, "Only an admin can do this for everyone.")
    return None if for_everyone else user["id"]


@router.get("/instructions")
def show_instructions(user: User, db: Db):
    rows = db.execute(
        "SELECT user_id, text FROM shifu_instructions WHERE user_id = %s OR user_id IS NULL", [user["id"]]
    ).fetchall()
    found = {row["user_id"]: row["text"] for row in rows}
    return {"everyone": found.get(None, ""), "mine": found.get(user["id"], "")}


@router.put("/instructions", status_code=204)
def change_instructions(new: Instructions, user: User, db: Db):
    db.execute(
        """INSERT INTO shifu_instructions (user_id, text) VALUES (%s, %s)
           ON CONFLICT (user_id) DO UPDATE SET text = excluded.text""",
        [_owner(user, new.for_everyone), new.text.replace("\x00", "")],
    )


@router.get("/skills")
def list_skills(user: User, db: Db):
    return db.execute(
        f"SELECT id, name, description, steps, user_id IS NULL AS for_everyone {MINE_OR_SHARED}", [user["id"]]
    ).fetchall()


@router.post("/skills", status_code=201)
def add_skill(new: Skill, user: User, db: Db):
    owner = _owner(user, new.for_everyone)
    count = db.execute(
        "SELECT count(*) AS n FROM shifu_skills WHERE user_id IS NOT DISTINCT FROM %s", [owner]
    ).fetchone()["n"]
    if count >= MAX_SKILLS:
        raise HTTPException(409, f"There can't be more than {MAX_SKILLS} skills. Delete one first.")
    return _save(
        db,
        "INSERT INTO shifu_skills (name, description, steps, user_id) VALUES (%s, %s, %s, %s) RETURNING id",
        new,
        [owner],
    )


@router.put("/skills/{skill_id}")
def change_skill(skill_id: int, new: Skill, user: User, db: Db):
    _find_to_change(db, user, skill_id)
    return _save(
        db,
        """UPDATE shifu_skills SET name = %s, description = %s, steps = %s, user_id = %s
           WHERE id = %s RETURNING id""",
        new,
        [_owner(user, new.for_everyone), skill_id],
    )


@router.delete("/skills/{skill_id}", status_code=204)
def delete_skill(skill_id: int, user: User, db: Db):
    _find_to_change(db, user, skill_id)
    db.execute("DELETE FROM shifu_skills WHERE id = %s", [skill_id])


def _save(db: psycopg.Connection, sql: str, new: Skill, rest: list) -> dict:
    texts = [text.replace("\x00", "") for text in (new.name, new.description, new.steps)]
    try:
        return db.execute(sql, [*texts, *rest]).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, f"There is already a skill called {new.name}.") from None


def find_skill(db: psycopg.Connection, user: dict, skill_id: int) -> dict:
    found = db.execute(
        "SELECT * FROM shifu_skills WHERE id = %s AND (user_id = %s OR user_id IS NULL)",
        [skill_id, user["id"]],
    ).fetchone()
    if not found:
        raise HTTPException(404, "This skill does not exist any more.")
    return found


def _find_to_change(db: psycopg.Connection, user: dict, skill_id: int) -> None:
    _owner(user, find_skill(db, user, skill_id)["user_id"] is None)


def skill_by_name(db: psycopg.Connection, user: dict, name: str) -> dict | None:
    skills = db.execute(f"SELECT * {MINE_OR_SHARED}", [user["id"]]).fetchall()
    return next((skill for skill in skills if skill["name"].lower() == name.strip().lower()), None)


def instructions_for(db: psycopg.Connection, user: dict) -> str:
    """What Shifu gets with each question, after its own rules."""
    parts = []
    texts = show_instructions(user, db)
    for who, text in (("an admin, for everyone", texts["everyone"]), ("the person", texts["mine"])):
        if text:
            parts += [f'<instructions from="{who}">', text, "</instructions>"]
    return "\n".join(parts)


def skills_for(db: psycopg.Connection, user: dict) -> str:
    """The skills that Shifu can read with use_skill."""
    skills = {skill["name"].lower(): skill for skill in reversed(list_skills(user, db))}
    lines = [f"- {skill['name']}: {skill['description']}" for skill in reversed(skills.values())]
    return "\n".join(["<skills>", *lines, "</skills>"]) if lines else ""
