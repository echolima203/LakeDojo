"""What reading from every kind of database has in common."""

import errno
import json
import socket
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol

import pyarrow as pa

from .lake import LakeError
from .outside import Dialect

CONNECT_SECONDS = 10
BATCH = 20_000
MAX_TABLES = 500_000
"""An SAP system has more than 100,000."""


class RemoteError(LakeError):
    """What the other database answered. The message can quote a value from it."""


class NoRows(RemoteError):
    """A web API answered without any rows, so nobody knows the columns."""


class Session(Protocol):
    """An open connection. `connect` of each kind makes one, or raises a ConnectionError."""

    dialect: Dialect
    """Only databases have this."""

    def __enter__(self) -> "Session": ...

    def __exit__(self, *_) -> None: ...

    def cancel(self) -> None:
        """Stops what is running. Can be called from another thread, and more than once."""

    def tables(self) -> list[dict]:
        """The tables and views that this account can read, each with the SELECT that reads it."""

    def place(self, table: dict) -> str:
        """How to write one of these tables in a query. Only databases have this."""

    def first_rows(self, table: dict, count: int) -> pa.Table:
        """The start of one of these tables."""

    def columns(self, table: dict) -> list[dict]:
        """The columns of one of these tables: name, type, kind (time, number or other) and whether
        it is a part of the primary key. Empty when there is no such table. Only databases have this."""

    def since(self, query: str, column: str, value) -> str:
        """The same query, but only the rows where this column is at least this value, or empty.
        Only databases have this."""

    def read(self, query: str) -> Iterator[pa.Table]:
        """The result in parts, so that a large one fits in memory. The first part can be empty.

        Takes only one SELECT, and refuses everything that can change something.
        """


def make_table_entry(session: "Session", schema: str, name: str, view: bool) -> dict:
    """A table as `tables` gives it."""
    place = session.place({"schema": schema, "name": name})
    return {"schema": schema, "name": name, "sql": f"SELECT * FROM {place}", "view": bool(view)}


def make_schema(columns: Iterable[tuple[str | None, pa.DataType]]) -> pa.Schema:
    """Gives every column a name of its own."""
    fields, used = [], set()
    for number, (given, kind) in enumerate(columns, 1):
        name = given = given or f"column{number}"
        extra = 1
        while name.lower() in used:
            extra += 1
            name = f"{given}_{extra}"
        used.add(name.lower())
        fields.append(pa.field(name, kind))
    return pa.schema(fields)


def make_table(rows: list[tuple], schema: pa.Schema) -> pa.Table:
    columns = zip(*rows, strict=True) if rows else [()] * len(schema)
    arrays = [
        pa.array([READ[kind](value) for value in values] if kind in READ else values, kind)
        for values, kind in zip(columns, schema.types, strict=True)
    ]
    return pa.table(arrays, schema=schema)


def _text(value) -> str | None:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str, ensure_ascii=False)
    return str(value)


READ = {pa.string(): _text, pa.float64(): lambda value: None if value is None else float(value)}


# The names of the simple types in all of these databases.
TIMES = {
    "date", "datetime", "datetime2", "datetimeoffset", "smalldatetime",
    "timestamp", "timestamp_ltz", "timestamp_ntz", "timestamp_tz", "timestamptz",
}  # fmt: skip
NUMBERS = {
    "bigint", "byte", "decimal", "double", "float", "float4", "float8", "int", "int2", "int4", "int8",
    "long", "mediumint", "money", "numeric", "real", "short", "smallint", "smallmoney", "tinyint", "year",
}  # fmt: skip


def see_columns(found: Iterable[tuple[str, str, bool]]) -> list[dict]:
    """The name, the type and whether it is in the primary key, as `columns` gives them."""
    kinds = dict.fromkeys(TIMES, "time") | dict.fromkeys(NUMBERS, "number")
    return [
        {"name": name, "type": kind.lower(), "kind": kinds.get(kind.lower(), "other"), "key": bool(key)}
        for name, kind, key in found
    ]


def rows_since(query: str, column: str, value: str) -> str:
    """The column and the value are already written the way the database wants them."""
    query = query.strip().rstrip(";")
    return f"SELECT * FROM (\n{query}\n) AS lakedojo_new WHERE {column} >= {value} OR {column} IS NULL"


def written(value, moment: str, moment_with_zone: str, day: str) -> str:
    """A number, or a time in one of these forms, which have {} where the time goes."""
    if isinstance(value, datetime):
        if value.tzinfo:
            return moment_with_zone.format(value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"))
        return moment.format(value.strftime("%Y-%m-%d %H:%M:%S.%f"))
    if isinstance(value, date):
        return day.format(value.isoformat())
    return format(value, "f") if isinstance(value, Decimal) else repr(value)


def reach(host: str, port: int) -> None:
    """Raises the error that says the most when nothing answers there."""
    try:
        socket.create_connection((host, port), CONNECT_SECONDS, all_errors=True).close()
    except ExceptionGroup as group:
        # A name can have several addresses, and often there is no network for the IPv6 one. That
        # says nothing about the server.
        errors = group.exceptions
        raise next((e for e in errors if e.errno != errno.ENETUNREACH), errors[0]) from None
