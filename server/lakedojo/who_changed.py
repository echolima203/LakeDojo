"""Writes down who made a version of a table, and how."""

import logging
import threading
from contextlib import contextmanager, suppress
from datetime import datetime

import duckdb
import psycopg

log = logging.getLogger("lakedojo")

_changing: dict[tuple[str, str], list[dict]] = {}
_lock = threading.Lock()


@contextmanager
def noted(state, user: dict, schema: str, table: str, action: str, detail: datetime | None = None):
    """Around a change to a table. A mistake in here never stops the change."""
    key, mine = (schema, table), {"alone": True}
    with _lock:
        others = _changing.setdefault(key, [])
        if others:
            # Then nobody can tell which version is whose, and a wrong name is worse than none.
            mine["alone"] = False
            for other in others:
                other["alone"] = False
        others.append(mine)
    try:
        before = _version(state, schema, table)
        yield
        with _lock:
            alone = mine["alone"]
        after = _version(state, schema, table)
        if alone and before is not None and after and after != before:
            _write_down(state, user, schema, table, before, after, action, detail)
    finally:
        with _lock:
            others.remove(mine)
            if not others:
                _changing.pop(key, None)


def is_changing(schema: str, table: str) -> bool:
    with _lock:
        return (schema, table) in _changing


def _version(state, schema: str, table: str) -> str | None:
    try:
        return state.lake.version(schema, table) if table in state.lake.tables(schema) else ""
    except duckdb.Error:
        log.warning("Could not read the version of %s.%s", schema, table, exc_info=True)
        return None


def _write_down(state, user, schema, table, before, after, action, detail) -> None:
    with suppress(psycopg.Error), state.pool.connection() as db:
        db.execute(
            """INSERT INTO table_versions
               SELECT id, %s, %s, %s, %s, %s, %s FROM schemas WHERE name = %s ON CONFLICT DO NOTHING""",
            [table, after, before, user["id"], action, detail, schema],
        )
