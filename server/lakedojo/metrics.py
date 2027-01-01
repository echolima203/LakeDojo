"""Agreed metrics: how a number such as revenue is calculated here. People look them up, and Shifu
uses them. An admin writes them. Whoever can't read the tables behind one doesn't see it.
"""

import uuid
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

from .api import Admin, Db, SignedIn, User, who
from .catalog import visible_schemas
from .connections import CONNECTIONS
from .lake import LakeError
from .statement import understand
from .workspace import run_and_record

router = APIRouter(prefix="/api/metrics")

MAX_METRICS = 50
"""Shifu gets all of them with each question."""


class Metric(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    also: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    meaning: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    sql: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]


def list_metrics(db: psycopg.Connection, user: dict) -> list[dict]:
    """Those whose tables this person can read."""
    schemas = {schema["name"] for schema in visible_schemas(db, user)}
    connections = {row["name"] for row in db.execute(CONNECTIONS, who(user))}
    metrics = db.execute(
        """SELECT m.id, m.name, also, meaning, sql, reads, u.name AS updated_by, updated_at
           FROM metrics m LEFT JOIN users u ON u.id = m.updated_by ORDER BY lower(m.name)"""
    ).fetchall()
    return [
        metric
        for metric in metrics
        if all(read[0] in (schemas if len(read) == 2 else connections) for read in metric["reads"])
    ]


@router.get("")
def show_metrics(user: User, db: Db):
    return list_metrics(db, user)


def try_sql(state, user: dict, sql: str, what: str = "A metric") -> tuple[list[list[str]], str | None]:
    """What it reads, and its first value now. A metric or an example that doesn't work helps nobody."""
    try:
        statement = understand(sql)
        if statement.kind != "select":
            raise LakeError(f"{what} can only read, so it needs a SELECT.")
        if statement.params:
            raise LakeError(f"{what} can't have parameters such as $city.")
    except LakeError as problem:
        raise HTTPException(422, str(problem)) from None
    reads = {
        *statement.reads,
        *((table.connection, table.schema, table.name) for table in statement.outside),
        *((name,) for name, _ in statement.remote),
    }
    if not reads:
        raise HTTPException(422, "This SQL reads no table.")
    result = run_and_record(state, user, uuid.uuid4(), sql, source="metric")
    if result["status"] != "done":
        raise HTTPException(422, f"The SQL doesn't work: {result['error'] or 'it was stopped.'}")
    return sorted(map(list, reads)), result["rows"][0][0] if result["rows"] else None


def _save(state, user: dict, new: Metric, metric_id: int | None = None) -> dict:
    reads, value = try_sql(state, user, new.sql)
    values = [text.replace("\x00", "") for text in (new.name, new.also, new.meaning, new.sql)]
    values += [Jsonb(reads), user["id"]]
    with state.pool.connection() as db:
        try:
            if metric_id is None:
                db.execute("LOCK TABLE metrics IN SHARE ROW EXCLUSIVE MODE")
                if db.execute("SELECT count(*) AS n FROM metrics").fetchone()["n"] >= MAX_METRICS:
                    raise HTTPException(409, f"There can't be more than {MAX_METRICS} metrics.")
                saved = db.execute(
                    """INSERT INTO metrics (name, also, meaning, sql, reads, updated_by)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                    values,
                ).fetchone()
            else:
                saved = db.execute(
                    """UPDATE metrics SET name = %s, also = %s, meaning = %s, sql = %s, reads = %s,
                           updated_by = %s, updated_at = now() WHERE id = %s RETURNING id""",
                    [*values, metric_id],
                ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, f"There is already a metric called {new.name}.") from None
    if not saved:
        raise HTTPException(404, "This metric does not exist any more.")
    return saved | {"value": value}


def _only_admins(user: dict) -> None:
    if user["role"] != "admin":
        raise HTTPException(403, "Only an admin can change the agreed metrics.")


@router.post("", status_code=201)
def add_metric(new: Metric, user: SignedIn, request: Request):
    _only_admins(user)
    return _save(request.app.state, user, new)


@router.put("/{metric_id}")
def change_metric(metric_id: int, new: Metric, user: SignedIn, request: Request):
    _only_admins(user)
    return _save(request.app.state, user, new, metric_id)


@router.delete("/{metric_id}", status_code=204)
def delete_metric(metric_id: int, user: Admin, db: Db):
    if not db.execute("DELETE FROM metrics WHERE id = %s RETURNING id", [metric_id]).fetchone():
        raise HTTPException(404, "This metric does not exist any more.")


def for_shifu(db: psycopg.Connection, user: dict, chosen: list) -> str:
    """The metrics that go with a question. With chosen tables, only those that need no others."""
    allowed = {tuple(part.lower() for part in table) for table in chosen}
    lines = []
    for metric in list_metrics(db, user):
        if chosen and not all(tuple(p.lower() for p in read) in allowed for read in metric["reads"]):
            continue
        also = f' also="{metric["also"]}"' if metric["also"] else ""
        lines += [f'<metric name="{metric["name"]}"{also}>', metric["meaning"], metric["sql"], "</metric>"]
    return "\n".join(["<metrics>", *lines, "</metrics>"]) if lines else ""
