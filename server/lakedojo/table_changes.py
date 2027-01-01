"""Changes to tables that Shifu proposes, and that only the person can accept.

LakeDojo reads the statement itself. What the person sees, such as the table, the number of rows
and the warning, comes from there and from the table, never from what Shifu says about it.
"""

import threading
import uuid
from collections.abc import Callable
from contextlib import suppress
from typing import Annotated

import duckdb
import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

from . import query_log
from .api import SignedIn, mine
from .catalog import find_schema
from .connections import remotes_for
from .lake import LakeError, quote
from .runner import Stopped, TooBusy
from .statement import VIEW_KINDS, Statement, understand
from .trash import newest, put_back, throw_away
from .views import version
from .who_changed import noted
from .workspace import check_rights, run_and_record

router = APIRouter(prefix="/api/shifu")

SHOWN_ROWS = 20
CAN_BE_PROPOSED = (
    "select", "copy", "create", "replace", "insert", "update", "delete", "drop",
    "create_view", "replace_view", "drop_view",
)  # fmt: skip
PROPOSE_WITH = (
    "A proposal is one CREATE TABLE ... AS SELECT, CREATE OR REPLACE TABLE ... AS SELECT, INSERT, UPDATE, "
    "DELETE, DROP TABLE, CREATE VIEW, CREATE OR REPLACE VIEW or DROP VIEW. The person can run other "
    "statements in a SQL cell."
)

_running: set[str] = set()
_lock = threading.Lock()


# Looking at a change, without making it


def look(state, user: dict, sql: str, starts: Callable[[uuid.UUID], None] = lambda _: None) -> dict:
    """What the change would do now. Raises a LakeError or HTTPException when it can't be made.
    `starts` hears of each query, so that it can be stopped."""
    statement = understand(sql)
    if statement.kind == "select":
        raise LakeError("This is not a change. Use run_sql for a SELECT.")
    if statement.remote:
        raise LakeError(
            "A change can't use remote_query, remote_files or remote_api here. Read a table of a connected "
            "database as connection.schema.table."
        )
    if statement.kind == "copy":
        raise LakeError("COPY INTO belongs in a SQL cell of a notebook, which a job can run.")
    if statement.kind not in CAN_BE_PROPOSED:
        raise LakeError(PROPOSE_WITH)
    if statement.params:
        raise LakeError("Values with a $ only work in a SELECT.")
    check_rights(state, user, statement)
    if statement.nothing:
        raise LakeError(statement.nothing)
    lake, (schema, name) = state.lake, statement.target
    if statement.kind in VIEW_KINDS:
        return _look_at_view(state, user, statement, sql, starts)
    exists = name in lake.tables(schema)
    if statement.kind == "create" and exists:
        raise LakeError(
            f"There is already a table called {name} in {schema}. Choose another name, or replace it with "
            "CREATE OR REPLACE TABLE if the person wants that."
        )
    if statement.kind != "drop" and not statement.outside:
        state.runner.try_out(statement)
    kind = "create" if statement.kind == "replace" and not exists else statement.kind
    change = {
        "kind": kind,
        "table": f"{schema}.{name}",
        "sql": sql.strip(),
        "version": lake.version(schema, name) if exists else "",
        "total": None,
        "affected": None,
        "columns": [],
        "rows": [],
        "can_undo": True,
        "state": "open",
    }

    def read(query: str) -> dict:
        return _read(state, user, query, starts)

    def count(rows: str) -> int:
        return int(read(f"SELECT count(*) FROM {rows}")["rows"][0][0])

    target = f"{quote(schema)}.{quote(name)}"
    rest = statement.rest.strip().rstrip(";")
    if exists:
        change["total"] = count(target)
    if kind == "drop":
        change["affected"] = change["total"]
        return change
    if kind in ("create", "replace", "insert"):
        if statement.outside:
            # Only one question for the other database, because it can be slow or cost money.
            found = read(rest)
            columns = found["columns"]
            if kind == "insert":
                columns = _named_as_in_table(statement, lake.columns(schema, name), columns)
            change["affected"] = found["row_count"]
            return change | {"columns": columns, "rows": found["rows"][:SHOWN_ROWS]}
        new = f"(\n{rest}\n) AS new_rows"
        change["affected"] = count(new)
        shown = f"SELECT * FROM {new} LIMIT {SHOWN_ROWS}"
    else:
        where = f" {rest}" if kind == "delete" else _rows_of_update(rest, target)
        # It is only a help, so the change can still be proposed without it.
        try:
            change["affected"] = count(f"{target}{where}")
            shown = f"SELECT * FROM {target}{where} LIMIT {SHOWN_ROWS}"
        except LakeError:
            return change
    found = read(shown)
    columns = found["columns"]
    if kind == "insert":
        columns = _named_as_in_table(statement, lake.columns(schema, name), columns)
    return change | {"columns": columns, "rows": found["rows"]}


def _look_at_view(state, user: dict, statement: Statement, sql: str, starts) -> dict:
    now = version(state, *statement.target)
    kind = "create_view" if statement.kind == "replace_view" and not now else statement.kind
    change = {
        "kind": kind,
        "table": ".".join(statement.target),
        "sql": sql.strip(),
        "version": now,
        "total": None,
        "affected": None,
        "columns": [],
        "rows": [],
        "can_undo": kind in ("create_view", "drop_view"),
        "state": "open",
    }
    if kind == "drop_view":
        return change
    found = _read(
        state, user, f"SELECT * FROM (\n{statement.rest.strip().rstrip(';')}\n) LIMIT {SHOWN_ROWS}", starts
    )
    columns = found["columns"]
    if statement.columns:
        columns = _named_as_in_table(statement, [], columns)
    return change | {"columns": columns, "rows": found["rows"]}


def _read(state, user: dict, sql: str, starts: Callable[[uuid.UUID], None]) -> dict:
    """With all the checks of any other query. It is not in the person's history."""
    statement = understand(sql)
    check_rights(state, user, statement)
    try:
        starts(run_id := uuid.uuid4())
        with query_log.logged(state, user, run_id, "shifu"):
            return state.runner.run(
                run_id, user["id"], statement, remotes=remotes_for(state, user, statement)
            )
    except TooBusy as problem:
        raise LakeError(str(problem)) from None
    except Stopped:
        raise LakeError("Stopped by the person.") from None


def _rows_of_update(rest: str, target: str) -> str:
    """From "a = 1 FROM x WHERE b = 2", the part that chooses the rows."""
    places, depth = {}, 0
    tokens = duckdb.tokenize(rest)
    for (start, _), (end, _) in zip(tokens, [*tokens[1:], (len(rest), None)], strict=True):
        word = rest[start:end].strip().lower()
        depth += word.startswith(("(", "[", "{")) - word.startswith((")", "]", "}"))
        if depth == 0 and word in ("from", "where"):
            places.setdefault(word, start)
    if "from" in places:
        return f" WHERE EXISTS (SELECT 1 {rest[places['from'] :]}\n)"
    return f" {rest[places['where'] :]}" if "where" in places else ""


def _named_as_in_table(statement: Statement, table: list[dict], columns: list[dict]) -> list[dict]:
    names = statement.columns or [column["name"] for column in table]
    if len(names) != len(columns):
        return columns
    return [column | {"name": name} for column, name in zip(columns, names, strict=True)]


def for_shifu(change: dict) -> str:
    """Without values from the table."""
    parts = [f"The person sees this, with what it would do to {change['table']}, and decides."]
    if change["affected"] is not None and change["kind"] != "drop":
        parts.append(f"It is about {change['affected']:,} rows.")
    if change["columns"]:
        parts.append(f"Columns: {', '.join(f'{c["name"]} ({c["type"]})' for c in change['columns'])}.")
    return " ".join([*parts, "Nothing has changed yet."])


def past_changes(rows: list[dict]) -> list[str]:
    """What became of the earlier proposals in a chat, for Shifu."""
    said = {
        "open": "not accepted until now",
        "done": "accepted, so it was run",
        "undone": "accepted, and then undone by the person",
    }
    return [
        f"- {event['kind']} {event['table']}: {said[event['state']]}"
        for row in rows
        for event in row["events"]
        if event["type"] == "change"
    ]


# What the person does with it


class Accept(BaseModel):
    version: Annotated[str, StringConstraints(max_length=40)]
    """The version of the table that the person was looking at."""


class _Change:
    """One proposal of a chat of this person, which nobody else is working on."""

    def __init__(self, state, user: dict, question: int, change: str) -> None:
        self.state, self.user, self.question, self.id = state, user, question, change

    def __enter__(self) -> "_Change":
        with _lock:
            if self.id in _running:
                raise HTTPException(409, "This is already running.")
            _running.add(self.id)
        try:
            with self.state.pool.connection() as db:
                found = db.execute(
                    """SELECT events, status FROM questions q JOIN chats c ON c.id = chat_id
                       WHERE q.id = %s AND c.user_id = %s AND c.workspace_id = %s""",
                    [self.question, *mine(self.user)],
                ).fetchone()
            events = found["events"] if found else []
            self.now = next((e for e in events if e["type"] == "change" and e["id"] == self.id), None)
            if not self.now or found["status"] == "running":
                raise HTTPException(404, "This proposal does not exist any more.")
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_) -> None:
        with _lock:
            _running.discard(self.id)

    def save(self, **news) -> dict:
        self.now |= news
        with self.state.pool.connection() as db:
            _replace(db, self.question, self.now)
        return self.now

    @property
    def table(self) -> tuple[str, str]:
        schema, name = self.now["table"].split(".", 1)
        return schema, name

    def version(self) -> str:
        """Of the table as it is now. Empty when there is none."""
        return version(self.state, *self.table)


def _replace(db: psycopg.Connection, question: int, change: dict) -> None:
    events = db.execute("SELECT events FROM questions WHERE id = %s FOR UPDATE", [question]).fetchone()
    if events:
        news = [change if e.get("id") == change["id"] else e for e in events["events"]]
        db.execute("UPDATE questions SET events = %s WHERE id = %s", [Jsonb(news), question])


def _problem(error: Exception) -> HTTPException:
    return HTTPException(409, str(error))


@router.post("/questions/{question_id}/changes/{change_id}/look")
def look_again(question_id: int, change_id: str, user: SignedIn, request: Request):
    with _Change(request.app.state, user, question_id, change_id) as change:
        if change.now["state"] != "open":
            return change.now
        try:
            return change.save(**look(request.app.state, user, change.now["sql"]))
        except LakeError as problem:
            raise _problem(problem) from None


@router.post("/questions/{question_id}/changes/{change_id}/accept")
def accept(question_id: int, change_id: str, seen: Accept, user: SignedIn, request: Request):
    state = request.app.state
    with _Change(state, user, question_id, change_id) as change:
        if change.now["state"] != "open":
            raise HTTPException(409, "This was already done.")
        # The numbers in the warning must be true at this moment.
        if change.version() != seen.version or seen.version != change.now["version"]:
            raise HTTPException(412, "This table has changed in the meantime. Look at the new numbers first.")
        result = run_and_record(state, user, uuid.uuid4(), change.now["sql"], source="shifu")
        if result["status"] != "done":
            raise HTTPException(409, result["error"] or "This was stopped.")
        with suppress(duckdb.Error, LakeError):
            return change.save(state="done", after=change.version(), affected=result["row_count"])
        # It is done, only not possible to undo.
        return change.save(state="done", can_undo=False)


@router.post("/questions/{question_id}/changes/{change_id}/undo")
def undo(question_id: int, change_id: str, user: SignedIn, request: Request):
    state = request.app.state
    with _Change(state, user, question_id, change_id) as change:
        if change.now["state"] != "done" or not change.now["can_undo"]:
            raise HTTPException(409, "This can't be undone.")
        schema, name = change.table
        with state.pool.connection() as db:
            find_schema(db, user, schema, "write")
        if change.version() != change.now["after"]:
            raise HTTPException(
                409, "This table was changed again after this. Undoing it would also lose those changes."
            )
        try:
            if change.now["kind"] == "create_view":
                gone = run_and_record(
                    state, user, uuid.uuid4(), f"DROP VIEW {quote(schema)}.{quote(name)}", source="shifu"
                )
                if gone["status"] != "done":
                    raise LakeError(gone["error"] or "It was stopped.")
            elif change.now["kind"] == "create":
                throw_away(state, user, schema, name)
            elif change.now["kind"] in ("drop", "drop_view"):
                put_back(state, schema, newest(state, schema, name), name)
            else:
                with noted(state, user, schema, name, "undo"):
                    state.lake.go_back(schema, name, change.now["version"])
        except (LakeError, duckdb.Error) as problem:
            message = str(problem) if isinstance(problem, LakeError) else "The earlier version is gone."
            raise HTTPException(409, f"This can't be undone. {message}") from None
        return change.save(state="undone")
