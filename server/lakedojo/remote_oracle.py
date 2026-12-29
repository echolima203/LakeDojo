"""Reads from Oracle Database 12.1 and newer.

The fields of a connection mean: database is the name of the service.
"""

import re
import ssl
from collections.abc import Iterator
from typing import TYPE_CHECKING

import oracledb
import pyarrow as pa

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
    see_columns,
    written,
)

if TYPE_CHECKING:
    from .remote import Remote

# Long numbers keep all of their digits, and long texts come along with their row.
oracledb.defaults.fetch_decimals = True
oracledb.defaults.fetch_lobs = False

# Tables that Oracle made for itself are left out, and so are those in its recycle bin.
TABLES = f"""
    SELECT * FROM (
        SELECT owner, table_name, 0 FROM all_tables
        WHERE nested = 'NO' AND secondary = 'N' AND dropped = 'NO' AND NVL(iot_type, 'IOT') = 'IOT'
        UNION SELECT owner, view_name, 1 FROM all_views
    ) WHERE owner IN (SELECT username FROM all_users WHERE oracle_maintained = 'N')
    ORDER BY 1, 2 FETCH FIRST {MAX_TABLES} ROWS ONLY"""

COLUMNS = """
    SELECT c.column_name, c.data_type, CASE WHEN c.column_name IN (
            SELECT k.column_name FROM all_constraints p JOIN all_cons_columns k
                ON k.owner = p.owner AND k.constraint_name = p.constraint_name
            WHERE p.constraint_type = 'P' AND p.owner = c.owner AND p.table_name = c.table_name
        ) THEN 1 ELSE 0 END
    FROM all_tab_columns c WHERE c.owner = :1 AND c.table_name = :2 ORDER BY c.column_id"""

# The usual names of what Oracle calls something else. A date there also has a time.
NAMES = {
    "number": "numeric",
    "date": "datetime",
    "varchar2": "varchar",
    "nvarchar2": "nvarchar",
    "binary_double": "double",
    "binary_float": "real",
    "timestamp with time zone": "timestamptz",
    "timestamp with local time zone": "timestamp_ltz",
}

# Everything else arrives as text.
TYPES = {
    oracledb.DB_TYPE_BINARY_DOUBLE: pa.float64(),
    oracledb.DB_TYPE_BINARY_FLOAT: pa.float32(),
    oracledb.DB_TYPE_BINARY_INTEGER: pa.int64(),
    oracledb.DB_TYPE_BOOLEAN: pa.bool_(),
    oracledb.DB_TYPE_DATE: pa.timestamp("us"),
    oracledb.DB_TYPE_TIMESTAMP: pa.timestamp("us"),
    oracledb.DB_TYPE_TIMESTAMP_TZ: pa.timestamp("us", tz="UTC"),
    oracledb.DB_TYPE_TIMESTAMP_LTZ: pa.timestamp("us", tz="UTC"),
    oracledb.DB_TYPE_RAW: pa.binary(),
    oracledb.DB_TYPE_LONG_RAW: pa.binary(),
    oracledb.DB_TYPE_BLOB: pa.binary(),
}
# What the driver would change, such as a time that loses its zone.
ASKED_AS = {
    oracledb.DB_TYPE_TIMESTAMP_TZ: "SYS_EXTRACT_UTC({})",
    oracledb.DB_TYPE_TIMESTAMP_LTZ: "SYS_EXTRACT_UTC({})",
    oracledb.DB_TYPE_JSON: "JSON_SERIALIZE({} RETURNING CLOB)",
    oracledb.DB_TYPE_VECTOR: "FROM_VECTOR({} RETURNING CLOB)",
    oracledb.DB_TYPE_INTERVAL_DS: "TO_CHAR({})",
    oracledb.DB_TYPE_INTERVAL_YM: "TO_CHAR({})",
}

ERRORS = (oracledb.Error, OSError, ValueError, OverflowError, pa.ArrowException)


def connect(remote: "Remote", minutes: float) -> "Session":
    secure = remote.encryption != "none"
    try:
        # This says more than the driver when nothing answers there.
        reach(remote.host, remote.port)
        con = oracledb.connect(
            user=remote.username,
            password=remote.password,
            host=remote.host,
            port=remote.port,
            service_name=remote.database,
            protocol="tcps" if secure else "tcp",
            ssl_context=_context(remote.encryption) if secure else None,
            ssl_server_dn_match=False,  # The context does this.
            tcp_connect_timeout=CONNECT_SECONDS,
            program="LakeDojo",
        )
    except ERRORS as error:
        message = _message(error)
        if secure and isinstance(error, (ssl.SSLError, oracledb.Error)) and "ORA-" not in message:
            message += " Many Oracle servers have no encryption on this port."
        raise ConnectionError(message) from None
    con.call_timeout = int(minutes * 60_000)
    return Session(remote.name, con)


def _context(encryption: str) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if encryption != "verified":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _quote(name: str) -> str:
    # No name can have such a quote in it.
    return '"' + name.replace('"', "") + '"'


MOMENT, WITH_ZONE = "TIMESTAMP '{}'", "TIMESTAMP '{} +00:00'"
DIALECT = Dialect(
    _quote,
    {
        # As a date, so that the server can use an index.
        "datetime": f"CAST({MOMENT} AS DATE)",
        "timestamp": MOMENT,
        "timestamptz": WITH_ZONE,
        "timestamp_ltz": WITH_ZONE,
    },
    zoned=frozenset(["timestamptz", "timestamp_ltz"]),
    # A text with other letters than the database knows would become something else.
    no_texts=frozenset(["nchar", "nvarchar"]),
    limit="FETCH FIRST {} ROWS ONLY",
    count="CAST(COUNT(*) AS NUMBER(18))",
    seconds_off=1,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, con: oracledb.Connection) -> None:
        self.name, self.con, self._stopped = name, con, False

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        # This also undoes the transaction.
        try:
            self.con.close()
        except oracledb.Error:
            pass  # The line is already gone.

    def cancel(self) -> None:
        self._stopped = True
        try:
            self.con.cancel()
        except ERRORS:
            pass  # It is already closed.

    def tables(self) -> list[dict]:
        return [make_table_entry(self, schema, name, view) for schema, name, view in self._all(TABLES)]

    def place(self, table: dict) -> str:
        return f"{_quote(table['schema'])}.{_quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return pa.concat_tables(self.read(f"{table['sql']} {DIALECT.limit.format(count)}"))

    def columns(self, table: dict) -> list[dict]:
        found = self._all(COLUMNS, [table["schema"], table["name"]])
        return see_columns((name, _name_of(kind), key) for name, kind, key in found)

    def _all(self, query: str, values: list | None = None) -> list[tuple]:
        try:
            with self.con.cursor() as cursor:
                return cursor.execute(query, values or []).fetchall()
        except ERRORS as error:
            raise self._error(error) from error

    def since(self, query: str, column: str, value) -> str:
        column, value = _quote(column), written(value, MOMENT, WITH_ZONE, "DATE '{}'")
        query = query.strip().rstrip(";")
        return f"SELECT * FROM (\n{query}\n) lakedojo_new WHERE {column} >= {value} OR {column} IS NULL"

    def read(self, query: str) -> Iterator[pa.Table]:
        # Oracle runs one statement at a time, and only a SELECT without code of its own fits
        # between these brackets.
        inner = f"(\n{query.strip().rstrip(';')}\n) lakedojo_query"
        try:
            with self.con.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                query = f"SELECT * FROM {inner}"
                cursor.parse(query)
                columns = cursor.description
                if any(column.type_code in ASKED_AS for column in columns):
                    query = f"SELECT {', '.join(map(_ask_for, columns))} FROM {inner}"
                schema = make_schema((column.name, _type(column)) for column in columns)
                cursor.arraysize = cursor.prefetchrows = 2000
                self._go_on()
                cursor.execute(query)
                size = BATCH
                while size == BATCH:
                    self._go_on()
                    rows = cursor.fetchmany(BATCH)
                    size = len(rows)
                    yield make_table(rows, schema)
        except ERRORS as error:
            raise self._error(error) from error

    def _go_on(self) -> None:
        if self._stopped:
            raise RemoteError(f"{self.name}: stopped.")

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {_message(error)}")


def _ask_for(column: oracledb.FetchInfo) -> str:
    name = _quote(column.name)
    return f"{ASKED_AS.get(column.type_code, '{}').format(name)} AS {name}"


def _name_of(kind: str) -> str:
    """TIMESTAMP(6) becomes timestamp."""
    short = re.sub(r"\(\d+\)", "", kind).lower()
    return NAMES.get(short, short)


def _type(column: oracledb.FetchInfo) -> pa.DataType:
    if column.type_code is oracledb.DB_TYPE_NUMBER:
        digits, scale = column.precision or 0, column.scale or 0
        # NUMBER(5, -2) holds whole hundreds, and NUMBER(2, 5) holds up to 0.00099.
        digits, scale = max(digits - min(scale, 0), min(scale + 1, 38)) if digits else 0, max(scale, 0)
        if column.scale == -127 or not 0 < digits <= 38:
            return pa.float64()
        return pa.int64() if scale == 0 and digits <= 18 else pa.decimal128(digits, scale)
    return TYPES.get(column.type_code, pa.string())


def _message(error: Exception) -> str:
    # Oracle adds a line with the address of a page about the error.
    text = re.sub(r"\s*\n(Help: )?https://docs\.oracle\.com\S*", "", str(error)).strip()
    return text or "it took too long."
