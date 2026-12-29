"""Reads from MySQL and MariaDB. It never writes there: every session is read-only."""

import re
import ssl
import threading
from collections.abc import Iterator
from datetime import date, datetime
from typing import TYPE_CHECKING

import pyarrow as pa
import pymysql
from pymysql.constants import ER, FIELD_TYPE, FLAG
from pymysql.converters import conversions, convert_date, convert_datetime
from pymysql.cursors import SSCursor

from .outside import Dialect
from .remote_base import (
    BATCH,
    CONNECT_SECONDS,
    MAX_TABLES,
    RemoteError,
    make_schema,
    make_table,
    make_table_entry,
    reach,
    rows_since,
    see_columns,
    written,
)

if TYPE_CHECKING:
    from .remote import Remote

ERRORS = (pymysql.Error, pa.ArrowException, OSError, ValueError, UnicodeError)
BINARY = 63
"""The character set of a column that holds bytes, not text."""

# The other types arrive as text.
TYPES = {
    FIELD_TYPE.TINY: pa.int32(),
    FIELD_TYPE.SHORT: pa.int32(),
    FIELD_TYPE.INT24: pa.int32(),
    FIELD_TYPE.YEAR: pa.int32(),
    FIELD_TYPE.LONG: pa.int64(),
    FIELD_TYPE.LONGLONG: pa.int64(),
    FIELD_TYPE.FLOAT: pa.float64(),
    FIELD_TYPE.DOUBLE: pa.float64(),
    FIELD_TYPE.DATE: pa.date32(),
    FIELD_TYPE.DATETIME: pa.timestamp("us"),
    FIELD_TYPE.TIMESTAMP: pa.timestamp("us", tz="UTC"),
    FIELD_TYPE.BIT: pa.binary(),
    FIELD_TYPE.GEOMETRY: pa.binary(),
}
DECIMALS = {FIELD_TYPE.DECIMAL, FIELD_TYPE.NEWDECIMAL}
WITH_BYTES = {
    FIELD_TYPE.TINY_BLOB,
    FIELD_TYPE.BLOB,
    FIELD_TYPE.MEDIUM_BLOB,
    FIELD_TYPE.LONG_BLOB,
    FIELD_TYPE.STRING,
    FIELD_TYPE.VAR_STRING,
    FIELD_TYPE.VARCHAR,
}

TABLES = f"""
    SELECT DISTINCT c.table_schema, c.table_name, t.table_type = 'VIEW'
    FROM information_schema.columns c JOIN information_schema.tables t
        ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.table_schema NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')
        AND FIND_IN_SET('select', c.privileges)
    ORDER BY 1, 2 LIMIT {MAX_TABLES}"""

COLUMNS = """
    SELECT column_name, data_type, column_key = 'PRI' FROM information_schema.columns
    WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position"""


def _day(value) -> date | None:
    """MySQL can hold days that don't exist, such as 0000-00-00. It uses them for "no date"."""
    found = convert_date(value)
    return found if isinstance(found, date) else None


def _moment(value) -> datetime | None:
    found = convert_datetime(value)
    return found if isinstance(found, datetime) else None


CONVERT = conversions | {
    FIELD_TYPE.DATE: _day,
    FIELD_TYPE.DATETIME: _moment,
    FIELD_TYPE.TIMESTAMP: _moment,
    # It can be longer than a day, or below zero.
    FIELD_TYPE.TIME: str,
}


def connect(remote: "Remote", minutes: float) -> "Session":
    def open_one(seconds: float) -> pymysql.Connection:
        return pymysql.connect(
            host=remote.host,
            port=remote.port,
            database=remote.database,
            user=remote.username,
            # The driver would write a text in latin1.
            password=remote.password.encode(),
            connect_timeout=CONNECT_SECONDS,
            # A little later than the server itself would stop.
            read_timeout=seconds,
            write_timeout=seconds,
            charset="utf8mb4",
            conv=CONVERT,
            program_name="LakeDojo",
            **_encryption(remote.encryption),
        )

    try:
        reach(remote.host, remote.port)
        con = open_one(minutes * 60 + 5)
        try:
            with con.cursor() as cursor:
                # Not everything knows the same setting for this.
                limit = (
                    f"max_statement_time = {minutes * 60}"
                    if "mariadb" in con.get_server_info().lower()
                    else f"max_execution_time = {int(minutes * 60_000)}"
                )
                cursor.execute(f"SET SESSION {limit}, time_zone = '+00:00'")
                cursor.execute("SET SESSION TRANSACTION READ ONLY")
                cursor.execute("START TRANSACTION READ ONLY")
        except BaseException:
            con._force_close()
            raise
    except ERRORS as error:
        raise ConnectionError(_message(error)) from None
    return Session(remote.name, con, lambda: open_one(5))


def _encryption(kind: str) -> dict:
    if kind == "none":
        return {"ssl_disabled": True}
    context = ssl.create_default_context()
    if kind == "required":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return {"ssl": context}


def _quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


DIALECT = Dialect(
    _quote,
    {"date": "DATE '{}'", "datetime": "TIMESTAMP '{}'", "timestamp": "TIMESTAMP '{}'"},
    odd_days=True,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, con: pymysql.Connection, open_another) -> None:
        self.name, self.con, self._open_another = name, con, open_another
        self._number = con.thread_id()
        self._closing = threading.Lock()
        self._closed = False

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        with self._closing:
            self._closed = True
            # A normal goodbye would first read the rest of the result.
            self.con._force_close()

    def cancel(self) -> None:
        # Only another connection can stop a query.
        with self._closing:
            if self._closed:
                return
            try:
                with self._open_another() as other, other.cursor() as cursor:
                    cursor.execute(f"KILL {self._number}")
            except ERRORS:
                pass  # It has just ended, or its time limit stops it.

    def tables(self) -> list[dict]:
        try:
            with self.con.cursor() as cursor:
                cursor.execute(TABLES)
                found = cursor.fetchall()
        except ERRORS as error:
            raise self._error(error) from error
        return [make_table_entry(self, schema, name, view) for schema, name, view in found]

    def place(self, table: dict) -> str:
        return f"{_quote(table['schema'])}.{_quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return next(self.read(f"{table['sql']} LIMIT {count}"))

    def columns(self, table: dict) -> list[dict]:
        try:
            with self.con.cursor() as cursor:
                cursor.execute(COLUMNS, (table["schema"], table["name"]))
                found = cursor.fetchall()
        except ERRORS as error:
            raise self._error(error) from error
        return see_columns(found)

    def since(self, query: str, column: str, value) -> str:
        # The session is in UTC, so a time needs no zone.
        value = written(value, "TIMESTAMP '{}'", "TIMESTAMP '{}'", "DATE '{}'")
        return rows_since(query, _quote(column), value)

    def read(self, query: str) -> Iterator[pa.Table]:
        query = query.strip().rstrip(";")
        try:
            self._check(query)
            cursor = self.con.cursor(SSCursor)
            cursor.execute(query)
            kinds = [_type(field) for field in cursor._result.fields]
            schema = make_schema(zip((c[0] for c in cursor.description), kinds, strict=True))
            size = BATCH
            while size == BATCH:
                rows = cursor.fetchmany(BATCH)
                size = len(rows)
                yield make_table(rows, schema)
        except ERRORS as error:
            raise self._error(error) from error

    def _check(self, query: str) -> None:
        """Only a SELECT fits between these brackets, and none that writes a file on the server.

        The driver sends one statement at a time. What isn't complete by itself, such as a
        query that closes the bracket, fails when it runs without them.
        """
        with self.con.cursor() as cursor:
            try:
                cursor.execute(f"EXPLAIN SELECT * FROM (\n{query}\n) AS lakedojo_query")
            except pymysql.Error as error:
                # Two columns with the same name are fine without the brackets.
                if error.args[0] == ER.DUP_FIELDNAME:
                    return
                if error.args[0] == ER.PARSE_ERROR and not re.match(
                    r"[\s(]*(select|with|table|values)\b", query, re.IGNORECASE
                ):
                    raise RemoteError(f"{self.name}: Only one SELECT can be used here.") from None
                raise

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {_message(error)}")


def _message(error: Exception) -> str:
    # The driver gives a number and a text.
    if isinstance(error, pymysql.Error) and len(error.args) > 1:
        return str(error.args[1]).strip()
    return str(error).strip() or type(error).__name__


def _type(field) -> pa.DataType:
    unsigned = bool(field.flags & FLAG.UNSIGNED)
    if field.type_code in DECIMALS:
        # The length counts the sign and the point too.
        digits = field.length - (not unsigned) - (field.scale > 0)
        return pa.decimal128(digits, field.scale) if 0 < digits <= 38 else pa.float64()
    if field.type_code == FIELD_TYPE.LONGLONG and unsigned:
        # The highest ones don't fit in a whole number here.
        return pa.decimal128(20, 0)
    if field.type_code in WITH_BYTES and field.charsetnr == BINARY:
        return pa.binary()
    return TYPES.get(field.type_code, pa.string())
