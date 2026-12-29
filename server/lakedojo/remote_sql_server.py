"""Reads from SQL Server. It never writes there.

SQL Server has no read-only sessions, so there are two locks here. First the server itself
checks, without running it, that a query is a single SELECT. Then the query runs in a
transaction that is never committed.
"""

import re
import socket
import ssl
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pyarrow as pa
import pytds
import pytds.tls
from pytds.tds_base import PacketType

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

# By the number of the type in Microsoft's protocol. The other types arrive as text.
TYPES = {
    50: pa.bool_(),
    48: pa.int32(),  # tinyint
    52: pa.int32(),
    56: pa.int32(),
    127: pa.int64(),
    59: pa.float32(),
    62: pa.float64(),
    60: pa.decimal128(19, 4),  # money
    122: pa.decimal128(10, 4),  # smallmoney
    40: pa.date32(),
    58: pa.timestamp("us"),  # smalldatetime
    61: pa.timestamp("us"),  # datetime
    42: pa.timestamp("us"),  # datetime2
    43: pa.timestamp("us", tz="UTC"),  # datetimeoffset
    34: pa.binary(),  # image
    165: pa.binary(),
    173: pa.binary(),
    0: pa.binary(),  # geography, hierarchyid and other types made with .NET
}
DECIMALS = (106, 108)

TABLES = f"""
    SELECT TOP {MAX_TABLES} s.name, o.name, CASE o.type WHEN 'V' THEN 1 ELSE 0 END
    FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id
    WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0
        AND HAS_PERMS_BY_NAME(QUOTENAME(s.name) + '.' + QUOTENAME(o.name), 'OBJECT', 'SELECT') = 1
    ORDER BY 1, 2"""

COLUMNS = """
    SELECT c.name, TYPE_NAME(c.system_type_id), CASE WHEN EXISTS (
            SELECT 1 FROM sys.indexes i JOIN sys.index_columns k
                ON k.object_id = i.object_id AND k.index_id = i.index_id
            WHERE i.object_id = c.object_id AND i.is_primary_key = 1 AND k.column_id = c.column_id
        ) THEN 1 ELSE 0 END
    FROM sys.columns c WHERE c.object_id = OBJECT_ID(%s) ORDER BY c.column_id"""

# Prepares a cursor that only reads (16 and 1), which the server refuses for all but one SELECT.
CHECK = """
    DECLARE @plan int;
    EXEC sp_cursorprepare @plan OUTPUT, N'', %s, 1, 16, 1;
    IF @plan <> 0 EXEC sp_cursorunprepare @plan;"""
# The only SELECT that changes something: it uses up a number.
SEQUENCE = re.compile(r"\bnext(\s|/\*.*?\*/|--[^\n]*)+value(\s|/\*.*?\*/|--[^\n]*)+for\b", re.I | re.S)

ERRORS = (pytds.Error, OSError, ValueError, OverflowError, pa.ArrowException)


def connect(remote: "Remote", minutes: float) -> "Session":
    try:
        # The driver would keep trying a wrong server or port for a while, and then not say why.
        reach(remote.host, remote.port)
        con = pytds.connect(
            remote.host,
            port=remote.port,
            database=remote.database,
            user=remote.username,
            password=remote.password,
            login_timeout=CONNECT_SECONDS,
            timeout=minutes * 60,
            cafile=None if remote.encryption == "none" else remote.encryption,
            appname="LakeDojo",
        )
    except ERRORS as error:
        raise ConnectionError(_message(error)) from None
    return Session(remote.name, con)


def _quote(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


MOMENT = "CAST('{}' AS datetime2(6))"
DIALECT = Dialect(
    _quote,
    {
        "date": "CAST('{}' AS date)",
        "datetime": MOMENT,
        "datetime2": MOMENT,
        "smalldatetime": MOMENT,
        "datetimeoffset": "CAST('{} +00:00' AS datetimeoffset(6))",
    },
    text="N'{}'",
    zoned=frozenset(["datetimeoffset"]),
    top=True,
    count="COUNT_BIG(*)",
    no_texts=frozenset(["text"]),
    seconds_off=1,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, con: pytds.Connection) -> None:
        self.name, self.con = name, con
        line = con._tds_socket.sock
        self._line: socket.socket = line.line if isinstance(line, _Encrypted) else line

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        # This also undoes the transaction.
        self._line.close()

    def cancel(self) -> None:
        # Without the line the server stops the query.
        try:
            self._line.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # It is already closed.

    def tables(self) -> list[dict]:
        try:
            with self.con.cursor() as cursor:
                found = cursor.execute(TABLES).fetchall()
        except ERRORS as error:
            raise self._error(error) from error
        return [make_table_entry(self, schema, name, view) for schema, name, view in found]

    def place(self, table: dict) -> str:
        return f"{_quote(table['schema'])}.{_quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return next(self.read(table["sql"].replace("SELECT", f"SELECT TOP {count}", 1)))

    def columns(self, table: dict) -> list[dict]:
        try:
            with self.con.cursor() as cursor:
                place = self.place(table)
                found = cursor.execute(COLUMNS, (place,)).fetchall()
        except ERRORS as error:
            raise self._error(error) from error
        return see_columns(found)

    def since(self, query: str, column: str, value) -> str:
        moment, zone, day = (
            "CAST('{}' AS datetime2(6))",
            "CAST('{} +00:00' AS datetimeoffset(6))",
            "CAST('{}' AS date)",
        )
        return rows_since(query, _quote(column), written(value, moment, zone, day))

    def read(self, query: str) -> Iterator[pa.Table]:
        try:
            with self.con.cursor() as cursor:
                if SEQUENCE.search(query):
                    raise RemoteError(f"{self.name}: NEXT VALUE FOR changes something, so it can't be used.")
                cursor.execute(CHECK, (query,))
                while cursor.nextset():
                    pass
                cursor.execute(query)
                schema = make_schema((column[0], _type(column)) for column in cursor.description)
                size = BATCH
                while size == BATCH:
                    rows = cursor.fetchmany(BATCH)
                    size = len(rows)
                    yield make_table(rows, schema)
        except ERRORS as error:
            raise self._error(error) from error

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {_message(error)}")


def _type(column: tuple) -> pa.DataType:
    _, code, _, _, precision, scale, _ = column
    if code in DECIMALS:
        return pa.decimal128(precision, scale)
    return TYPES.get(code, pa.string())


def _message(error: Exception) -> str:
    # The errors of the driver have an empty second part. After a few attempts it only says why inside.
    text = str(error.args[0] if isinstance(error, pytds.Error) and error.args else error).strip()
    return text or (_message(error.__cause__) if error.__cause__ else "it took too long.")


# Encryption. The driver would need another library for it, which it uses in a way that new
# versions of that library no longer allow. Python's own is enough, and also checks the name of
# the server. The version of the driver is fixed in requirements.in because of this part.


def _context(encryption: str) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if encryption != "verified":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    # The handshake goes inside packets of the older protocol, which has no TLS 1.3.
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    return context


def _encrypt(session) -> None:
    login, writer, reader = session.conn._login, session._writer, session._reader
    line = _Encrypted(session.conn.sock, login.tls_ctx, login.server_name)
    while True:
        try:
            line.tls.do_handshake()
            break
        except ssl.SSLWantReadError:
            writer.begin_packet(PacketType.PRELOGIN)
            writer.write(line.outgoing.read())
            writer.flush()
            if reader.begin_response().type != PacketType.PRELOGIN:
                raise pytds.Error("The server did not answer the request for encryption.") from None
            while not reader.stream_finished():
                line.incoming.write(reader.recv(4096))
    session.conn.sock = writer._transport = reader._transport = line


class _Encrypted:
    """Looks like a socket for the driver."""

    def __init__(self, line: socket.socket, context: ssl.SSLContext, server: str) -> None:
        self.line, self.incoming, self.outgoing = line, ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = context.wrap_bio(self.incoming, self.outgoing, server_hostname=server)

    def gettimeout(self) -> float | None:
        return self.line.gettimeout()

    def settimeout(self, timeout: float | None) -> None:
        self.line.settimeout(timeout)

    def sendall(self, data, flags: int = 0) -> None:
        self.tls.write(data)
        self.line.sendall(self.outgoing.read())

    def recv(self, size: int, flags: int = 0) -> bytes:
        while True:
            try:
                return self.tls.read(size)
            except ssl.SSLZeroReturnError:
                return b""
            except ssl.SSLWantReadError:
                if self.outgoing.pending:
                    self.line.sendall(self.outgoing.read())
                data = self.line.recv(65536)
                if not data:
                    return b""
                self.incoming.write(data)

    def recv_into(self, buffer, size: int = 0, flags: int = 0) -> int:
        data = self.recv(size or len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def close(self) -> None:
        self.line.close()


pytds.tls.OPENSSL_AVAILABLE = True
pytds.tls.create_context = _context
pytds.tls.establish_channel = _encrypt
