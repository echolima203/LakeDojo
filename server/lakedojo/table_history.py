"""The versions of a table: who made them, looking at an older one, and going back to it.

Every change makes a new version in the storage by itself. This writes down who made it, and
deletes old ones when an admin wants that.
"""

import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from typing import Annotated

import duckdb
import psycopg
from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, Field

from .api import Admin, Db, SignedIn, User
from .catalog import Storage, find_schema
from .lake import LakeError
from .query_log import delete_old
from .trash import empty_old
from .who_changed import is_changing, noted

router = APIRouter(prefix="/api")

SHOWN = 200
ONE_CHANGE = timedelta(seconds=1)
# Nothing runs this long, so a file that is older and in no version was left behind.
LEFT_BEHIND = timedelta(days=3)

VersionId = Annotated[str, Path(pattern=r"^\d{1,20}$")]

log = logging.getLogger("lakedojo")


def history(db: psycopg.Connection, lake, schema: dict, table: str) -> list[dict]:
    """The versions that a person would know, with the newest first."""
    versions = lake.versions(schema["name"], table)
    notes = {
        row["version"]: row
        for row in db.execute(
            """SELECT version, before, action, detail, u.name AS person
               FROM table_versions v LEFT JOIN users u ON u.id = user_id
               WHERE schema_id = %s AND table_name = %s""",
            [schema["id"], table],
        )
    }
    places = {version["id"]: place for place, version in enumerate(versions)}
    steps: set[int] = set()
    for version, note in notes.items():
        if version in places:
            steps.update(range(places.get(note["before"], places[version] - 1) + 1, places[version]))
    found = []
    for place, version in enumerate(versions):
        note = notes.get(version["id"])
        after = versions[place + 1] if place + 1 < len(versions) else None
        # When all rows are replaced, there is a moment without rows that nobody ever saw.
        emptied = version["rows"] == 0 and version["action"] == "delete" and not note
        joined = version["action"] == "tidy" and found
        if joined or place in steps or (emptied and after and after["at"] - version["at"] < ONE_CHANGE):
            continue
        known = {key: note[key] for key in ("action", "detail", "person")} if note else {}
        found.append({"detail": None, "person": None, **version, **known})
    return found[::-1]


# The page of a table


def _table(db: psycopg.Connection, lake, user: dict, schema: str, table: str, level: str) -> dict:
    found = find_schema(db, user, schema, level)
    if table not in lake.tables(schema):
        raise HTTPException(404, "This table does not exist.")
    return found


def _find(lake, schema: str, table: str, version: str) -> dict:
    found = next((one for one in lake.versions(schema, table) if one["id"] == version), None)
    if not found:
        raise HTTPException(404, "This version does not exist any more.")
    return found


@router.get("/schemas/{name}/tables/{table}/versions")
def list_versions(name: str, table: str, user: User, db: Db, lake: Storage):
    schema = _table(db, lake, user, name, table, "read")
    versions = history(db, lake, schema, table)
    keep = db.execute("SELECT keep_days FROM history_settings").fetchone()["keep_days"]
    return {"versions": versions[:SHOWN], "more": len(versions) > SHOWN, "keep_days": keep}


@router.get("/schemas/{name}/tables/{table}/versions/{version}")
def show_version(name: str, table: str, version: VersionId, user: User, db: Db, lake: Storage):
    _table(db, lake, user, name, table, "read")
    found = _find(lake, name, table, version)
    return {**found, **lake.rows_of_version(name, table, version)}


@router.post("/schemas/{name}/tables/{table}/versions/{version}/restore", status_code=204)
def restore_version(name: str, table: str, version: VersionId, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        _table(db, state.lake, user, name, table, "write")
    found = _find(state.lake, name, table, version)
    if version == state.lake.version(name, table):
        raise HTTPException(409, "The table already has this version.")
    try:
        with noted(state, user, name, table, "restore", found["at"]):
            state.lake.go_back(name, table, version)
    except duckdb.TransactionException:
        raise HTTPException(409, "Others are changing this table right now. Try it again.") from None


# How long to keep them


class HistorySettings(BaseModel):
    keep_days: Annotated[int, Field(ge=1, le=3650)] | None


@router.get("/table-history/settings")
def show_settings(_: Admin, db: Db):
    return db.execute("SELECT keep_days FROM history_settings").fetchone()


@router.put("/table-history/settings", status_code=204)
def change_settings(new: HistorySettings, _: Admin, db: Db):
    db.execute("UPDATE history_settings SET keep_days = %s", [new.keep_days])


class Tidying:
    """Once a day, empties the trash and the query log of what is there too long, joins the files of tables
    that changed a lot, and deletes the versions that are too old, when an admin has set how old that is."""

    def __init__(self, state) -> None:
        self.state = state
        self.seconds = float(os.environ.get("LAKEDOJO_JOBS_CHECK_SECONDS", "10")) * 60
        self._closed = threading.Event()

    def open(self) -> None:
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self) -> None:
        self._closed.set()

    def _watch(self) -> None:
        while not self._closed.wait(self.seconds):
            try:
                if settings := self._due():
                    delete_old(self.state)
                    empty_old(self.state)
                    self.tidy(settings["keep_days"])
            except Exception:
                log.exception("Could not tidy the tables")

    def _due(self) -> dict | None:
        with self.state.pool.connection() as db:
            return db.execute(
                """UPDATE history_settings SET tidied_at = now()
                   WHERE coalesce(tidied_at, '-infinity') < now() - interval '1 day' RETURNING keep_days"""
            ).fetchone()

    def tidy(self, keep_days: int | None) -> None:
        lake, now = self.state.lake, datetime.now(UTC)
        for schema in lake.schemas():
            for table in lake.tables(schema):
                if self._closed.is_set():
                    return
                if is_changing(schema, table):
                    continue
                try:
                    lake.join_files(schema, table)
                    if keep_days:
                        lake.forget_versions(
                            schema, table, now - timedelta(days=keep_days), now - LEFT_BEHIND
                        )
                except (duckdb.Error, LakeError):
                    log.warning("Could not tidy %s.%s", schema, table, exc_info=True)
