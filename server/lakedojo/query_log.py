"""The log of every query, for admins, who turn it on or off.

It says who ran a query, when, where and how it ended. Private queries stay private: their SQL is never
written in the log, and neither are errors, which can quote data. Only the SQL of a saved query that
everyone in the workspace can read is in it.
"""

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .api import Admin, Db
from .runner import Stopped

router = APIRouter(prefix="/api/query-log")

DAYS = 90
"""How long the log keeps a query."""
PAGE = 100
Source = Literal["sql", "notebook", "dashboard", "app", "job", "alert", "shifu", "metric", "api"]
ENABLED = "coalesce((SELECT enabled FROM query_log_switches ORDER BY id DESC LIMIT 1), false)"


def begin(
    db: psycopg.Connection, user: dict, run_id: uuid.UUID, source: Source, sql: str, item_id: int | None
) -> None:
    """Writes that a query starts, when the log is on."""
    db.execute(
        f"""INSERT INTO query_log (id, user_id, workspace_id, source, name, sql)
            SELECT %(id)s, %(user)s, %(workspace)s, %(source)s, i.name, i.content
            FROM (SELECT {ENABLED} AS enabled) AS now
            LEFT JOIN items i ON i.id = %(item)s AND i.kind = 'query' AND i.everyone IS NOT NULL
                AND i.deleted_at IS NULL AND btrim(i.content, E' \\t\\r\\n') = btrim(%(sql)s, E' \\t\\r\\n')
            WHERE now.enabled""",
        {
            "id": run_id,
            "user": user["id"],
            "workspace": user["workspace"],
            "source": source,
            "item": item_id,
            "sql": sql,
        },
    )


def end(db: psycopg.Connection, run_id: uuid.UUID, status: str, seconds: float) -> None:
    """Also when the log was turned off while the query ran."""
    db.execute("UPDATE query_log SET status = %s, seconds = %s WHERE id = %s", [status, seconds, run_id])


@contextmanager
def logged(state, user: dict, run_id: uuid.UUID, source: Source) -> Iterator[None]:
    """Around a query that isn't in anyone's history."""
    with state.pool.connection() as db:
        begin(db, user, run_id, source, "", None)
    started, status = time.monotonic(), "failed"
    try:
        yield
        status = "done"
    except Stopped:
        status = "stopped"
        raise
    finally:
        with state.pool.connection() as db:
            end(db, run_id, status, time.monotonic() - started)


def delete_old(state) -> None:
    """Once a day."""
    with state.pool.connection() as db:
        db.execute("DELETE FROM query_log WHERE started_at < now() - make_interval(days => %s)", [DAYS])


class Switch(BaseModel):
    enabled: bool


@router.get("/settings")
def show_settings(_: Admin, db: Db):
    last = db.execute(
        """SELECT enabled, at, name AS person FROM query_log_switches s JOIN users u ON u.id = s.user_id
           ORDER BY s.id DESC LIMIT 1"""
    ).fetchone()
    return {**(last or {"enabled": False, "at": None, "person": None}), "days": DAYS}


@router.put("/settings")
def change_settings(new: Switch, user: Admin, db: Db):
    db.execute("LOCK TABLE query_log_switches IN SHARE ROW EXCLUSIVE MODE")
    db.execute(
        f"INSERT INTO query_log_switches (enabled, user_id) SELECT %s, %s WHERE {ENABLED} <> %s",
        [new.enabled, user["id"], new.enabled],
    )
    return show_settings(user, db)


@router.get("")
def show_log(
    _: Admin,
    db: Db,
    person: int | None = None,
    workspace: int | None = None,
    source: Source | None = None,
    status: Literal["running", "done", "failed", "stopped"] | None = None,
    before: Annotated[datetime | None, Query()] = None,
    before_id: uuid.UUID | None = None,
):
    """The newest first, a page at a time. `before` and `before_id` are of the last one on the page before.
    Of every workspace, because an admin is in all of them."""
    if (before is None) != (before_id is None):
        raise HTTPException(422, "Give both before and before_id, or neither.")
    found = db.execute(
        """SELECT l.id, u.name AS person, w.name AS workspace, l.source, l.status, l.started_at, l.seconds,
               l.name, l.sql
           FROM query_log l JOIN users u ON u.id = l.user_id LEFT JOIN workspaces w ON w.id = l.workspace_id
           WHERE (%(person)s::bigint IS NULL OR l.user_id = %(person)s)
               AND (%(workspace)s::bigint IS NULL OR l.workspace_id = %(workspace)s)
               AND (%(source)s::text IS NULL OR l.source = %(source)s)
               AND (%(status)s::text IS NULL OR l.status = %(status)s)
               AND (%(before)s::timestamptz IS NULL
                    OR (l.started_at, l.id) < (%(before)s::timestamptz, %(before_id)s::uuid))
           ORDER BY l.started_at DESC, l.id DESC LIMIT %(many)s""",
        {
            "person": person,
            "workspace": workspace,
            "source": source,
            "status": status,
            "before": before,
            "before_id": before_id,
            "many": PAGE + 1,
        },
    ).fetchall()
    return {"queries": found[:PAGE], "more": len(found) > PAGE}
