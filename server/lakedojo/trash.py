"""The trash: deleted tables, views and items stay for a month, and can be put back."""

import logging
import os
from typing import Annotated

import duckdb
import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

from .api import Db, SignedIn, User, who
from .catalog import SCHEMAS, find_schema
from .lake import TRASH, LakeError
from .views import find_view

router = APIRouter(prefix="/api/trash")

DAYS = int(os.environ.get("LAKEDOJO_TRASH_DAYS", "30"))
ABOUT_TABLES = ("table_notes", "table_versions")

log = logging.getLogger("lakedojo")


def _hidden(trash_id: int) -> str:
    return f"{TRASH}{trash_id}"


# Tables and views


def throw_away(state, user: dict, schema: str, name: str) -> None:
    """A table or a view. The rights are already checked. Raises a LakeError when there is none."""
    with state.pool.connection() as db:
        # Together with the schema, so that nobody deletes that meanwhile.
        home = db.execute("SELECT id FROM schemas WHERE name = %s FOR SHARE", [schema]).fetchone()
        if not home:
            raise LakeError("This schema does not exist.")
        is_view = find_view(db, schema, name) is not None
        if not is_view and name not in state.lake.tables(schema):
            raise LakeError(f"There is no table called {name} in the schema {schema}.")
        row = None
        if is_view:
            row = db.execute(
                """DELETE FROM views WHERE schema_id = %s AND name = %s
                   RETURNING jsonb_build_object('sql', sql, 'names', names, 'columns', columns,
                       'maker_id', maker_id) AS view""",
                [home["id"], name],
            ).fetchone()["view"]
        new = db.execute(
            """INSERT INTO table_trash (schema_id, name, view, deleted_by)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            [home["id"], name, row and Jsonb(row), user["id"]],
        ).fetchone()["id"]
        _rename_notes(db, home["id"], name, _hidden(new))
        if not is_view:
            # Last, because this can't be taken back when something else goes wrong.
            state.lake.rename_table(schema, name, _hidden(new))


def _rename_notes(db: psycopg.Connection, schema_id: int, old: str, new: str) -> None:
    for about in ABOUT_TABLES:
        db.execute(f"DELETE FROM {about} WHERE schema_id = %s AND table_name = %s", [schema_id, new])
        db.execute(
            f"UPDATE {about} SET table_name = %s WHERE schema_id = %s AND table_name = %s",
            [new, schema_id, old],
        )


def rename(state, schema: str, name: str, new: str) -> None:
    """A table gets another name in its schema."""
    with state.pool.connection() as db:
        home = db.execute("SELECT id FROM schemas WHERE name = %s FOR SHARE", [schema]).fetchone()
        if find_view(db, schema, new) or new in state.lake.tables(schema):
            raise LakeError(f"There is already a table or a view called {new} in {schema}.")
        _rename_notes(db, home["id"], name, new)
        state.lake.rename_table(schema, name, new)


def put_back(state, schema: str, thrown: dict, name: str) -> None:
    with state.pool.connection() as db:
        if not db.execute("DELETE FROM table_trash WHERE id = %s RETURNING id", [thrown["id"]]).fetchone():
            raise LakeError("This is not in the trash any more.")
        if find_view(db, schema, name) or name in state.lake.tables(schema):
            raise LakeError(
                f"There is now another table or view called {name} in {schema}. Rename that one first, or "
                "choose another name."
            )
        _rename_notes(db, thrown["schema_id"], _hidden(thrown["id"]), name)
        if view := thrown["view"]:
            db.execute(
                """INSERT INTO views (schema_id, name, sql, names, columns, maker_id)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [
                    thrown["schema_id"],
                    name,
                    view["sql"],
                    view["names"],
                    Jsonb(view["columns"]),
                    view["maker_id"],
                ],
            )
        else:
            state.lake.rename_table(schema, _hidden(thrown["id"]), name)


def newest(state, schema: str, name: str) -> dict:
    """For UNDROP: the table with this name that was deleted last."""
    with state.pool.connection() as db:
        found = db.execute(
            """SELECT t.* FROM table_trash t JOIN schemas s ON s.id = schema_id
               WHERE s.name = %s AND t.name = %s ORDER BY t.deleted_at DESC LIMIT 1""",
            [schema, name],
        ).fetchone()
    if not found:
        raise LakeError(f"There is no table called {name} of the schema {schema} in the trash.")
    return found


def _for_good(state, db: psycopg.Connection, thrown: dict) -> None:
    hidden = _hidden(thrown["id"])
    if not thrown["view"] and hidden in state.lake.tables(thrown["schema"], trash=True):
        state.lake.drop_table(thrown["schema"], hidden)
    for about in ABOUT_TABLES:
        db.execute(
            f"DELETE FROM {about} WHERE schema_id = %s AND table_name = %s", [thrown["schema_id"], hidden]
        )
    db.execute("DELETE FROM table_trash WHERE id = %s", [thrown["id"]])


TABLES = """
    SELECT t.id, t.schema_id, t.name, t.view, t.deleted_at, s.name AS schema, u.name AS deleted_by
    FROM table_trash t JOIN schemas s ON s.id = t.schema_id LEFT JOIN users u ON u.id = t.deleted_by"""


def _find_table(db: psycopg.Connection, user: dict, trash_id: int) -> dict:
    found = db.execute(f"{TABLES} WHERE t.id = %s", [trash_id]).fetchone()
    if found:
        try:
            find_schema(db, user, found["schema"], "write")
            return found
        except HTTPException:
            pass
    raise HTTPException(404, "This is not in the trash any more.")


# Queries, notebooks, dashboards and apps


def _find_item(db: psycopg.Connection, user: dict, item_id: int) -> dict:
    found = db.execute(
        """SELECT id, kind, name FROM items
           WHERE id = %s AND owner_id = %s AND workspace_id = %s AND deleted_at IS NOT NULL FOR UPDATE""",
        [item_id, user["id"], user["workspace"]],
    ).fetchone()
    if not found:
        raise HTTPException(404, "This is not in the trash any more.")
    return found


# The page


@router.get("")
def show(user: User, db: Db):
    """What this person can put back: their own items, and the tables of schemas that they may change."""
    items = db.execute(
        """SELECT i.id, i.kind, i.name, i.deleted_at, u.name AS deleted_by
           FROM items i LEFT JOIN users u ON u.id = i.deleted_by
           WHERE i.owner_id = %(user)s AND i.workspace_id = %(workspace)s AND i.deleted_at IS NOT NULL
           ORDER BY i.deleted_at DESC""",
        who(user),
    ).fetchall()
    writable = [row["name"] for row in db.execute(SCHEMAS, who(user)) if row["access"] in ("write", "manage")]
    tables = db.execute(f"{TABLES} WHERE s.name = ANY(%s) ORDER BY t.deleted_at DESC", [writable]).fetchall()
    return {
        "days": DAYS,
        "items": items,
        "tables": [
            {key: row[key] for key in ("id", "name", "schema", "deleted_at", "deleted_by")}
            | {"is_view": row["view"] is not None}
            for row in tables
        ],
    }


@router.post("/items/{item_id}/restore", status_code=204)
def restore_item(item_id: int, user: User, db: Db):
    _find_item(db, user, item_id)
    db.execute("UPDATE items SET deleted_at = NULL, deleted_by = NULL WHERE id = %s", [item_id])


@router.delete("/items/{item_id}", status_code=204)
def delete_item(item_id: int, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        item = _find_item(db, user, item_id)
        db.execute("DELETE FROM items WHERE id = %s", [item_id])
    if item["kind"] == "app":
        state.apps.forget(item_id)


class PutBack(BaseModel):
    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")] | None = None
    """Another name than it had."""


@router.post("/tables/{trash_id}/restore")
def restore_table(trash_id: int, new: PutBack, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        thrown = _find_table(db, user, trash_id)
    name = new.name or thrown["name"]
    try:
        put_back(state, thrown["schema"], thrown, name)
    except LakeError as problem:
        raise HTTPException(409, str(problem)) from None
    return {"schema": thrown["schema"], "name": name}


@router.delete("/tables/{trash_id}", status_code=204)
def delete_table(trash_id: int, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        _for_good(state, db, _find_table(db, user, trash_id))


def empty_old(state) -> None:
    """Once a day: deletes for good what is in the trash for too long."""
    old = "deleted_at < now() - make_interval(days => %s)"
    with state.pool.connection() as db:
        apps = db.execute(f"DELETE FROM items WHERE {old} RETURNING id, kind", [DAYS]).fetchall()
        tables = db.execute(f"{TABLES} WHERE t.{old}", [DAYS]).fetchall()
    for app in apps:
        if app["kind"] == "app":
            state.apps.forget(app["id"])
    for table in tables:
        try:
            with state.pool.connection() as db:
                _for_good(state, db, table)
        except (duckdb.Error, LakeError):
            log.warning("Could not empty the trash", exc_info=True)
