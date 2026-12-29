"""Reads from SAP HANA 2.0 and SAP HANA Cloud.

The fields of a connection mean: database is the name of the tenant, or nothing when the port
already belongs to one.
"""

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.compute as pc
import pyhdb_rs

from .outside import Dialect
from .remote_base import (
    BATCH,
    MAX_TABLES,
    RemoteError,
    make_schema,
    make_table_entry,
    reach,
    rows_since,
    see_columns,
    written,
)

if TYPE_CHECKING:
    from .remote import Remote

# HANA shows an account only what it has a right to. Its own schemas are left out, except the
# one with the calculation views that were made in HANA Studio or by SAP BW.
TABLES = f"""
    SELECT * FROM (
        SELECT schema_name, table_name, 0 FROM sys.tables
        WHERE is_user_defined_type = 'FALSE' AND is_temporary = 'FALSE'
        UNION ALL SELECT schema_name, view_name, 1 FROM sys.views
    ) WHERE schema_name = '_SYS_BIC'
        OR (schema_name <> 'SYS' AND schema_name NOT LIKE '\\_SYS\\_%' ESCAPE '\\')
    ORDER BY 1, 2 LIMIT {MAX_TABLES}"""

COLUMNS = """
    SELECT c.column_name, c.data_type_name, CASE WHEN k.column_name IS NULL THEN 0 ELSE 1 END FROM (
        SELECT schema_name, table_name, column_name, data_type_name, position FROM sys.table_columns
        UNION ALL SELECT schema_name, view_name, column_name, data_type_name, position FROM sys.view_columns
    ) c LEFT JOIN sys.constraints k
        ON k.schema_name = c.schema_name AND k.table_name = c.table_name
        AND k.column_name = c.column_name AND k.is_primary_key = 'TRUE'
    WHERE c.schema_name = {} AND c.table_name = {} ORDER BY c.position"""

# The usual names of what HANA calls something else.
NAMES = {"integer": "int", "smalldecimal": "decimal", "seconddate": "datetime", "shorttext": "nvarchar"}

ERRORS = (pyhdb_rs.Error, OSError, ValueError, pa.ArrowException)
TIME = "YYYY-MM-DD HH24:MI:SS.FF6"


def connect(remote: "Remote", minutes: float) -> "Session":
    def line() -> pyhdb_rs.Connection:
        builder = (
            pyhdb_rs.ConnectionBuilder()
            .host(remote.host)
            .port(remote.port)
            .credentials(remote.username, remote.password)
            .config(pyhdb_rs.ConnectionConfig(read_timeout=minutes * 60, max_cached_statements=0))
            .application("LakeDojo")
        )
        if remote.database:
            builder = builder.database(remote.database)
        if remote.encryption != "none":
            safe = remote.encryption == "verified"
            kind = pyhdb_rs.TlsConfig
            builder = builder.tls(kind.with_system_roots() if safe else kind.insecure())
        return builder.build()

    try:
        # This says more than the driver when nothing answers there.
        reach(remote.host, remote.port)
        con = line()
        con.autocommit = False
    except ERRORS as error:
        raise ConnectionError(_why(error, remote)) from None
    return Session(remote.name, con, line)


def _why(error: Exception, remote: "Remote") -> str:
    message = _message(error)
    if "TLS" in message:
        if remote.encryption == "none":
            return "what answers on this port is not SAP HANA, or it only accepts encrypted connections."
        return (
            "the encrypted connection failed. Either this port has no encryption, or the certificate of the "
            'server is not from a known issuer. For the second, choose "Encrypted".'
        )
    if message == "Authentication failed":
        return "the name or the password is wrong, or the account is locked."
    if remote.database and "responded with an error" in message:
        return f'there is no database "{remote.database}", or it does not run.'
    return message


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


MOMENT = "TO_TIMESTAMP('{}')"
DIALECT = Dialect(
    _quote,
    {"date": "TO_DATE('{}')", "datetime": MOMENT, "timestamp": MOMENT},
    # Large texts can't be compared at all.
    no_texts=frozenset(["text"]),
    same_texts=True,
    texts_in_order=True,
    seconds_off=1,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, con: pyhdb_rs.Connection, line) -> None:
        self.name, self.con, self._line, self._stopped = name, con, line, False
        self._id = con.connection_id()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        # This also undoes the transaction.
        try:
            self.con.close()
        except pyhdb_rs.Error:
            pass  # The line is already gone.

    def cancel(self) -> None:
        self._stopped = True
        self._stop_there()

    def _stop_there(self) -> None:
        """Every account may stop its own sessions, but only through another one."""
        try:
            other = self._line()
            try:
                other.cursor().execute(f"ALTER SYSTEM CANCEL SESSION '{self._id}'")
            finally:
                other.close()
        except ERRORS:
            pass  # It is already closed.

    def tables(self) -> list[dict]:
        return [make_table_entry(self, schema, name, view) for schema, name, view in self._all(TABLES)]

    def place(self, table: dict) -> str:
        return f"{_quote(table['schema'])}.{_quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return pa.concat_tables(self.read(f"{table['sql']} LIMIT {count}"))

    def columns(self, table: dict) -> list[dict]:
        found = self._all(COLUMNS.format(_text(table["schema"]), _text(table["name"])))
        return see_columns((name, NAMES.get(kind.lower(), kind), key) for name, kind, key in found)

    def _all(self, query: str) -> list[tuple]:
        try:
            with self._run(query) as reader:
                return [row for part in reader for row in zip(*part.to_pydict().values(), strict=True)]
        except ERRORS as error:
            raise self._error(error) from error
        finally:
            self._undo()

    def _run(self, query: str) -> pa.RecordBatchReader:
        if self._stopped:
            raise RemoteError(f"{self.name}: stopped.")
        config = pyhdb_rs.ArrowConfig(batch_size=BATCH, decimal_rounding=pyhdb_rs.DecimalRounding.HalfEven)
        return pa.RecordBatchReader.from_stream(self.con.execute_arrow(query, config))

    def since(self, query: str, column: str, value) -> str:
        value = written(value, MOMENT, MOMENT, "TO_DATE('{}')")
        return rows_since(query, _quote(column), value)

    def read(self, query: str) -> Iterator[pa.Table]:
        # HANA runs one statement at a time, and only a SELECT fits between these brackets.
        inner = f"(\n{query.strip().rstrip(';')}\n) AS lakedojo_query"
        try:
            self.con.cursor().execute("SET TRANSACTION READ ONLY")
            with self._run(f"SELECT * FROM {inner} LIMIT 0") as reader:
                found = reader.schema
            asked = "*"
            # Two columns with the same name can't be asked for one by one.
            if len(set(found.names)) == len(found.names) and any(map(_ask_as, found)):
                asked = ", ".join(_ask_for(field) for field in found)
            schema = make_schema((field.name, _type(field.type)) for field in found)
            yield schema.empty_table()
            with self._run(f"SELECT {asked} FROM {inner}") as reader:
                for part in reader:
                    if self._stopped:
                        raise RemoteError(f"{self.name}: stopped.")
                    columns = map(_cast, part.columns, schema.types)
                    yield pa.table(list(columns), schema=schema)
        except ERRORS as error:
            if "timed out" in str(error).lower():
                self._stop_there()
            raise self._error(error) from error
        finally:
            self._undo()

    def _undo(self) -> None:
        try:
            self.con.rollback()
        except pyhdb_rs.Error:
            pass  # The line is already gone.

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {'stopped.' if self._stopped else _message(error)}")


def _ask_as(field: pa.Field) -> str | None:
    """For what the driver can't hand over: a time after 2262, and a DECIMAL without fixed digits
    that is very large or small."""
    if pa.types.is_timestamp(field.type):
        return f"TO_VARCHAR({{}}, '{TIME}')"
    return "TO_DOUBLE({})" if pa.types.is_decimal256(field.type) else None


def _ask_for(field: pa.Field) -> str:
    name = _quote(field.name)
    return f"{(_ask_as(field) or '{}').format(name)} AS {name}"


def _type(kind: pa.DataType) -> pa.DataType:
    if pa.types.is_timestamp(kind):
        return pa.timestamp("us")
    if pa.types.is_time(kind):
        return pa.time64("us")
    if pa.types.is_decimal256(kind):
        return pa.float64()
    if kind == pa.uint8():
        return pa.int16()
    return {pa.large_string(): pa.string(), pa.large_binary(): pa.binary()}.get(kind, kind)


def _cast(column: pa.Array, kind: pa.DataType) -> pa.Array:
    if pa.types.is_decimal256(column.type):
        # The direct way makes 0.49999999999999994 of 0.5.
        column = pc.cast(column, pa.string())
    return pc.cast(column, kind)


def _message(error: Exception) -> str:
    text = str(error)
    if "ARRAY" in text:
        return "LakeDojo can't read a column with an ARRAY. Leave this column out."
    text = re.sub(r"\s*\(severity: \w+\)", "", text)
    text = re.sub(r",? *SQLSTATE: \w+(, at position \d+)?|^External error: ", "", text)
    return text.strip() or "it took too long."
