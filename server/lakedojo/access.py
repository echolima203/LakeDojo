"""Who an owner shares something with: everyone, chosen people, or nobody."""

from typing import Literal

import psycopg
from fastapi import HTTPException
from pydantic import BaseModel

Kind = Literal["schema", "item", "connection"]
Level = Literal["read", "write"]
LEVELS = {None: 0, "read": 1, "write": 2, "manage": 3}


class PersonAccess(BaseModel):
    user_id: int
    level: Level


class Access(BaseModel):
    everyone: Level | None
    people: list[PersonAccess]


def people_with_access(db: psycopg.Connection, kind: Kind, thing_id: int, user: dict) -> list[dict]:
    """With what each of them is in the workspace of the person who asks. Nothing: not in it."""
    return db.execute(
        f"""SELECT user_id, u.name, u.email, role_in(%s, u.id) AS role, level
            FROM {kind}_access JOIN users u ON u.id = user_id
            WHERE {kind}_id = %s ORDER BY lower(u.name)""",
        [user["workspace"], thing_id],
    ).fetchall()


def save_access(db: psycopg.Connection, kind: Kind, thing_id: int, access: Access, user: dict) -> None:
    """`user` is who shares it. They can add people of their workspace, and keep who was there."""
    before = db.execute(
        f"DELETE FROM {kind}_access WHERE {kind}_id = %s RETURNING user_id", [thing_id]
    ).fetchall()
    known = {row["user_id"] for row in before} | {
        row["id"]
        for row in db.execute(
            "SELECT id FROM users WHERE id = ANY(%s) AND role_in(%s, id) IS NOT NULL",
            [[person.user_id for person in access.people], user["workspace"]],
        )
    }
    if not {person.user_id for person in access.people} <= known:
        raise HTTPException(422, "The list of people is not valid.")
    db.execute(f"UPDATE {kind}s SET everyone = %s WHERE id = %s", [access.everyone, thing_id])
    try:
        for person in access.people:
            db.execute(
                f"INSERT INTO {kind}_access VALUES (%s, %s, %s)", [thing_id, person.user_id, person.level]
            )
    except (psycopg.errors.UniqueViolation, psycopg.errors.ForeignKeyViolation):
        raise HTTPException(422, "The list of people is not valid.") from None
