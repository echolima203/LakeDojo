"""Postgres connection and schema migrations."""

import os
from importlib.resources import files
from pathlib import Path

from psycopg import Connection
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import ConnectionPool

# Any fixed number works; it stops two servers migrating at the same time.
MIGRATION_LOCK = 7_301_001


def connect_options() -> dict:
    options = {
        "host": os.environ.get("LAKEDOJO_DB_HOST", "localhost"),
        "port": os.environ.get("LAKEDOJO_DB_PORT", "5432"),
        "dbname": os.environ.get("LAKEDOJO_DB_NAME", "lakedojo"),
        "user": os.environ.get("LAKEDOJO_DB_USER", "lakedojo"),
        "row_factory": dict_row,
    }
    if path := os.environ.get("LAKEDOJO_DB_PASSWORD_FILE"):
        options["password"] = Path(path).read_text().strip()
    return options


def open_pool() -> ConnectionPool:
    pool = ConnectionPool(kwargs=connect_options(), min_size=1, max_size=10, open=True)
    pool.wait(timeout=60)
    return pool


def _scripts() -> dict[str, str]:
    folder = files("lakedojo") / "migrations"
    return {f.name: f.read_text() for f in folder.iterdir() if f.name.endswith(".sql")}


def known_migrations() -> list[str]:
    return sorted(_scripts())


def run_migrations(con: Connection, only: set[str] | None = None) -> None:
    con.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
    with con.cursor(row_factory=tuple_row) as cursor:
        done = {name for (name,) in cursor.execute("SELECT name FROM migrations")}
    for name, script in sorted(_scripts().items()):
        if name not in done and (only is None or name in only):
            con.execute(script)
            con.execute("INSERT INTO migrations VALUES (%s)", [name])


def migrate(pool: ConnectionPool) -> None:
    with pool.connection() as con:
        con.execute("SELECT pg_advisory_xact_lock(%s)", [MIGRATION_LOCK])
        run_migrations(con)
