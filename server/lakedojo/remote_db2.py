"""Reads from Db2 for Linux, UNIX and Windows."""

import re
import socket
import ssl
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pyarrow as pa

from .db2_line import Column, Db2Error, Line
from .outside import Dialect
from .remote_base import (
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

# The catalog shows every table to everybody, so this asks for those that the account can read.
TABLES = f"""
    WITH names (kind, name) AS (
        VALUES ('U', SESSION_USER), ('G', 'PUBLIC')
        UNION ALL SELECT 'G', "GROUP" FROM TABLE(SYSPROC.AUTH_LIST_GROUPS_FOR_AUTHID(SESSION_USER))
        UNION ALL SELECT 'R', rolename
            FROM TABLE(SYSPROC.AUTH_LIST_ROLES_FOR_AUTHID(SESSION_USER, 'U'))
    )
    SELECT RTRIM(t.tabschema), t.tabname, CASE t.type WHEN 'V' THEN 1 ELSE 0 END
    FROM syscat.tables t
    WHERE t.type IN ('T', 'V', 'S', 'N', 'A') AND t.tabschema NOT LIKE 'SYS%' AND (
        EXISTS (SELECT 1 FROM syscat.dbauth a JOIN names n ON a.grantee = n.name AND a.granteetype = n.kind
                WHERE a.dataaccessauth = 'Y')
        OR EXISTS (SELECT 1 FROM syscat.tabauth a
                   JOIN names n ON a.grantee = n.name AND a.granteetype = n.kind
                   WHERE a.tabschema = t.tabschema AND a.tabname = t.tabname
                       AND (a.selectauth <> 'N' OR a.controlauth = 'Y'))
        OR t.owner = SESSION_USER)
    ORDER BY 1, 2 FETCH FIRST {MAX_TABLES} ROWS ONLY"""

COLUMNS = """
    SELECT colname, typename, CASE WHEN keyseq IS NULL THEN 0 ELSE 1 END, codepage
    FROM syscat.columns WHERE tabschema = {} AND tabname = {} AND hidden <> 'S' ORDER BY colno"""

# The usual names of what Db2 calls something else.
NAMES = {"integer": "int", "character": "char", "vargraphic": "nvarchar", "graphic": "nchar"}

# Everything else arrives as text. An odd number is the same type, but it can be empty.
TYPES = {
    384: pa.date32(),
    392: pa.timestamp("us"),
    404: pa.binary(),
    492: pa.int64(),
    496: pa.int32(),
    500: pa.int16(),
    904: pa.binary(),
    908: pa.binary(),
    912: pa.binary(),
    2436: pa.bool_(),
}
TEXTS = {448, 452, 456}
# The only thing in a SELECT that stays used after LakeDojo undoes everything.
SEQUENCE = re.compile(r"\bnext(\s|/\*.*?\*/|--[^\n]*)+value\b|\bnextval\b", re.I | re.S)

ERRORS = (Db2Error, OSError, ValueError, OverflowError, pa.ArrowException)
ENCRYPTION_ERRORS = (ssl.SSLError, ConnectionError, TimeoutError)


def connect(remote: "Remote", minutes: float) -> "Session":
    sock = None
    try:
        # This says more when nothing answers there.
        reach(remote.host, remote.port)
        sock = socket.create_connection((remote.host, remote.port), CONNECT_SECONDS)
        if remote.encryption != "none":
            sock = _context(remote.encryption).wrap_socket(sock, server_hostname=remote.host)
        line = Line(sock, CONNECT_SECONDS)
        line.sign_in(remote.database, remote.username, remote.password)
        line.set_seconds(minutes * 60)
        return Session(remote.name, line)
    except ERRORS as error:
        if sock:
            sock.close()
        message = str(error) or "it took too long."
        if getattr(error, "code", 0) == -1060:
            message = "This account has no CONNECT right on the database."
        if sock and remote.encryption != "none" and isinstance(error, ENCRYPTION_ERRORS):
            message = message.rstrip(".") + ". Many Db2 servers have no encryption on this port."
        raise ConnectionError(message) from None


def _context(encryption: str) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if encryption != "verified":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


MOMENT, DAY = "TIMESTAMP '{}'", "DATE '{}'"
DIALECT = Dialect(
    _quote,
    {"date": DAY, "timestamp": MOMENT},
    limit="FETCH FIRST {} ROWS ONLY",
    count="COUNT_BIG(*)",
    # In a database with other letters, some would become something else.
    no_texts=frozenset(["nchar", "nvarchar"]),
    seconds_off=1,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, line: Line) -> None:
        self.name, self.line = name, line

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        self.line.close()

    def cancel(self) -> None:
        self.line.stop()

    def tables(self) -> list[dict]:
        return [make_table_entry(self, schema, name, view) for schema, name, view in self._all(TABLES)]

    def place(self, table: dict) -> str:
        return f"{_quote(table['schema'])}.{_quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return pa.concat_tables(self.read(f"{table['sql']} {DIALECT.limit.format(count)}"))

    def columns(self, table: dict) -> list[dict]:
        found = self._all(COLUMNS.format(_text(table["schema"]), _text(table["name"])))
        return see_columns((name, _name_of(kind, page), key) for name, kind, key, page in found)

    def _all(self, query: str) -> list[tuple]:
        try:
            return [row for part in self.line.query(query)[1] for row in part]
        except ERRORS as error:
            raise self._error(error) from error

    def since(self, query: str, column: str, value) -> str:
        return rows_since(query, _quote(column), written(value, MOMENT, MOMENT, DAY))

    def read(self, query: str) -> Iterator[pa.Table]:
        # Db2 has no read-only sessions. LakeDojo opens the query as a list of rows, which the server
        # refuses for all but a SELECT, and never commits. So even a SELECT that changes something
        # is undone when the line closes.
        try:
            if SEQUENCE.search(query):
                raise Db2Error("NEXT VALUE FOR changes something, so it can't be used.")
            columns, parts = self.line.query(query.strip().rstrip(";"))
            schema = make_schema((column.name, _type(column)) for column in columns)
            for rows in parts:
                yield make_table(rows, schema)
        except ERRORS as error:
            raise self._error(error) from error

    def _error(self, error: Exception) -> RemoteError:
        message = str(error) or "it took too long."
        if isinstance(error, Db2Error) and error.code:
            message = self._explain(error) or message
        return RemoteError(f"{self.name}: {message}")

    def _explain(self, error: Db2Error) -> str:
        """Db2 only sends the number of an error, and has the words for it in a function."""
        number, tokens = f"SQL{-error.code}", _text(error.tokens[:70])
        try:
            query = f"VALUES SYSPROC.SQLERRM('{number}', {tokens}, ';', 'en_US', 1)"
            rows = [row for part in self.line.query(query)[1] for row in part]
            return (rows[0][0] or "").strip()
        except (*ERRORS, LookupError):
            return ""


def _name_of(kind: str, code_page: int) -> str:
    short = kind.lower()
    if short in ("character", "varchar") and not code_page:
        return "varbinary"  # FOR BIT DATA
    return NAMES.get(short, short)


def _type(column: Column) -> pa.DataType:
    kind = column.kind & ~1
    if kind == 484:
        return pa.decimal128(column.precision, column.scale)
    if kind == 480:
        return pa.float32() if column.size == 4 else pa.float64()
    if kind in TEXTS and not column.code_page:
        return pa.binary()
    return TYPES.get(kind, pa.string())
