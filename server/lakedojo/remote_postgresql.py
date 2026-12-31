"""Reads from PostgreSQL. It never writes there: every session is read-only.

Only postgres_writer.py signs in to write.
"""

import threading
from collections.abc import Iterator
from typing import TYPE_CHECKING

import psycopg
import pyarrow as pa
from psycopg.pq import TransactionStatus

from .lake import quote
from .outside import Dialect
from .remote_base import (
    BATCH,
    CONNECT_SECONDS,
    MAX_TABLES,
    RemoteError,
    make_schema,
    make_table,
    make_table_entry,
    rows_since,
    see_columns,
    written,
)

if TYPE_CHECKING:
    from .remote import Remote

SSL_MODES = {"verified": "verify-full", "required": "require", "none": "disable"}

# The other types arrive as text.
TYPES = {
    "bool": pa.bool_(),
    "int2": pa.int32(),
    "int4": pa.int32(),
    "int8": pa.int64(),
    "oid": pa.int64(),
    "float4": pa.float64(),
    "float8": pa.float64(),
    "numeric": pa.float64(),
    "date": pa.date32(),
    "timestamp": pa.timestamp("us"),
    "timestamptz": pa.timestamp("us", tz="UTC"),
    "bytea": pa.binary(),
}

TABLES = f"""
    SELECT n.nspname AS schema, c.relname AS name, c.relkind IN ('v', 'm')
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
        AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%'
        AND has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')
    ORDER BY 1, 2 LIMIT {MAX_TABLES}"""

COLUMNS = """
    SELECT a.attname, t.typname, coalesce(a.attnum = ANY(i.indkey), false)
    FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_index i ON i.indrelid = a.attrelid AND i.indisprimary
    WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"""


def connect(remote: "Remote", minutes: float) -> "Session":
    return Session(remote.name, sign_in(remote, minutes))


def sign_in(remote: "Remote", minutes: float, read_only: bool = True, **more) -> psycopg.Connection:
    """`more` are settings of the driver that take the place of the usual ones."""
    settings = {
        "sslmode": SSL_MODES[remote.encryption],
        "sslrootcert": "system" if remote.encryption == "verified" else "",
        "options": f"-c default_transaction_read_only=on -c statement_timeout={int(minutes * 60_000)}",
    }
    try:
        con = psycopg.connect(
            host=remote.host,
            port=remote.port,
            dbname=remote.database,
            user=remote.username,
            password=remote.password,
            connect_timeout=CONNECT_SECONDS,
            application_name="LakeDojo",
            client_encoding="utf8",
            **settings | more,
        )
    except (psycopg.Error, UnicodeError) as error:
        raise ConnectionError(str(error).strip()) from None
    con.read_only = read_only
    return con


DIALECT = Dialect(
    quote,
    {"date": "DATE '{}'", "timestamp": "TIMESTAMP '{}'", "timestamptz": "TIMESTAMPTZ '{}+00:00'"},
    zoned=frozenset(["timestamptz"]),
    same_texts=True,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, con: psycopg.Connection) -> None:
        self.name, self.con = name, con
        self._closing = threading.Lock()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        with self._closing:
            self.con.close()

    def cancel(self) -> None:
        with self._closing:
            if self.con.closed or self.con.info.transaction_status == TransactionStatus.IDLE:
                return
            self.con.cancel_safe(timeout=5)

    def tables(self) -> list[dict]:
        with self._errors():
            found = self.con.execute(TABLES).fetchall()
        return [make_table_entry(self, schema, name, view) for schema, name, view in found]

    def place(self, table: dict) -> str:
        return f"{quote(table['schema'])}.{quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return next(self.read(f"{table['sql']} LIMIT {count}", count))

    def columns(self, table: dict) -> list[dict]:
        with self._errors():
            place = self.place(table)
            found = self.con.execute(COLUMNS, [place]).fetchall()
        return see_columns(found)

    def since(self, query: str, column: str, value) -> str:
        value = written(value, "TIMESTAMP '{}'", "TIMESTAMPTZ '{}+00:00'", "DATE '{}'")
        return rows_since(query, quote(column), value)

    def read(self, query: str, limit: int | None = None) -> Iterator[pa.Table]:
        # A cursor on the server takes only one SELECT or VALUES, and no statement that changes something.
        with self._errors(), self.con.cursor(name="lakedojo") as cursor:
            cursor.execute(query.strip().rstrip(";").encode())
            schema = self._schema(cursor)
            size = min(BATCH, limit or BATCH)
            rows = cursor.fetchmany(size)
            yield make_table(rows, schema)
            while limit is None and len(rows) == size:
                rows = cursor.fetchmany(size)
                yield make_table(rows, schema)

    def _schema(self, cursor: psycopg.ServerCursor) -> pa.Schema:
        columns = []
        for column in cursor.description:
            known = self.con.adapters.types.get(column.type_code)
            # Not for an array: it has the name of the type in it.
            simple = known and column.type_code == known.oid
            kind = TYPES.get(known.name, pa.string()) if simple else pa.string()
            if simple and known.name == "numeric" and 0 < (column.precision or 0) <= 38:
                if 0 <= (column.scale or 0) <= column.precision:
                    kind = pa.decimal128(column.precision, column.scale or 0)
            columns.append((column.name, kind))
        return make_schema(columns)

    def _errors(self) -> "_Errors":
        return _Errors(self.name)


class _Errors:
    def __init__(self, name: str) -> None:
        self.name = name

    def __enter__(self) -> None:
        pass

    def __exit__(self, kind, error, trace) -> None:
        if isinstance(error, (psycopg.Error, pa.ArrowException, UnicodeError)):
            raise RemoteError(f"{self.name}: {str(error).strip()}") from error
