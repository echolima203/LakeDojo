"""Reads from Snowflake, through its SQL API.

A query starts the warehouse, and Snowflake charges for the time that it runs. The lists of tables
and columns need no warehouse.

The fields of a connection mean: host is the address of the account, database is the database,
username is the name of the warehouse and password is a programmatic access token.
"""

import re
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import TYPE_CHECKING

import pyarrow as pa

from .outside import Dialect
from .remote_base import (
    RemoteError,
    make_schema,
    make_table,
    make_table_entry,
    rows_since,
    see_columns,
    written,
)
from .remote_web import ERRORS, WebSession, from_days, from_seconds, open_web, tables_of, with_zone

if TYPE_CHECKING:
    from .remote import Remote

STATEMENTS = "/api/v2/statements"
MAX_TABLES = 10_000
"""SHOW never gives more."""

# Everything else arrives as text: variants, objects, arrays, places on a map and times of a day.
TYPES = {
    "real": (pa.float64(), float),
    "boolean": (pa.bool_(), lambda value: value.lower() == "true"),
    "date": (pa.date32(), from_days),
    "binary": (pa.binary(), bytes.fromhex),
    "timestamp_ntz": (pa.timestamp("us"), from_seconds),
    "timestamp_ltz": (pa.timestamp("us", tz="UTC"), lambda value: with_zone(from_seconds(value))),
    # The seconds are since 1970 in UTC, and the zone comes behind them.
    "timestamp_tz": (
        pa.timestamp("us", tz="UTC"),
        lambda value: with_zone(from_seconds(value.split(" ")[0])),
    ),
    "time": (pa.string(), lambda value: from_seconds(value).time().isoformat()),
}
# How DESCRIBE calls them, and the usual name for it.
NAMES = {"number": "numeric", "float": "double"}


def connect(remote: "Remote", minutes: float) -> "Session":
    host = re.sub(r"^https?://", "", remote.host.strip()).split("/")[0]
    # Only the tests use a service without encryption.
    scheme = "http" if remote.encryption == "none" else "https"
    address = f"{scheme}://{host}" if remote.port == 443 else f"{scheme}://{host}:{remote.port}"
    session = Session(remote.name, address, remote.password.strip(), minutes)
    return open_web(
        session, host, remote.port, lambda: session.find(remote.database.strip(), remote.username.strip())
    )


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


DIALECT = Dialect(
    _quote,
    {
        "date": "DATE '{}'",
        "timestamp_ntz": "'{}'::TIMESTAMP_NTZ",
        "timestamp_ltz": "'{} +00:00'::TIMESTAMP_TZ",
        "timestamp_tz": "'{} +00:00'::TIMESTAMP_TZ",
    },
    zoned=frozenset(["timestamp_ltz", "timestamp_tz"]),
    same_texts=True,
    seconds_off=1,
)


class Session(WebSession):
    service = "Snowflake"
    dialect = DIALECT

    def __init__(self, name: str, address: str, token: str, minutes: float) -> None:
        super().__init__(
            name,
            address,
            {
                "Authorization": f"Bearer {token}",
                "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN",
            },
        )
        self.seconds = max(1, int(minutes * 60))
        self.database = self.warehouse = ""

    def _end(self, running: str) -> None:
        self.web.post(f"{STATEMENTS}/{running}/cancel", timeout=10)

    def _ask(self, method: str, path: str, **more) -> tuple[int, dict]:
        reply = self.web.request(method, path, **more)
        if reply.is_success:
            return reply.status_code, reply.json()
        try:
            problem = str(reply.json().get("message") or "")
        except (ValueError, AttributeError):
            problem = ""
        if reply.status_code == 401:
            raise RemoteError(f"Snowflake doesn't accept this access token. {problem}".strip())
        if reply.status_code in (301, 302, 303, 307, 308, 404) and not problem:
            raise RemoteError("This address is not a Snowflake account.")
        raise RemoteError(problem or f"Snowflake gave an error ({reply.status_code}).")

    def find(self, database: str, warehouse: str) -> None:
        """Finds how Snowflake writes the two names. This starts no warehouse."""
        self.warehouse = self._real_name("WAREHOUSES", warehouse, "warehouse")
        self.database = self._real_name("DATABASES", database, "database")

    def _real_name(self, kind: str, wanted: str, one: str) -> str:
        names = [row["name"] for row in self._show(f"SHOW {kind}")]
        same = [name for name in names if name.lower() == wanted.lower()]
        if not same:
            raise RemoteError(f"There is no {one} called {wanted}, or the token's role may not use it.")
        return wanted if wanted in same else same[0]

    def _show(self, statement: str) -> list[dict]:
        answer = self._run(statement)
        names = [column["name"].lower() for column in answer["resultSetMetaData"]["rowType"]]
        return [dict(zip(names, row, strict=True)) for page in self._pages(answer) for row in page]

    def _run(self, statement: str) -> dict:
        body = {
            "statement": statement,
            "timeout": self.seconds,
            # Never more than one, whatever the account allows.
            "parameters": {"multi_statement_count": "1"},
        }
        if self.warehouse:
            body["warehouse"] = self.warehouse
        if self.database:
            body["database"] = self.database
        # With an id of our own, a request that is sent twice runs once.
        about = {"requestId": str(uuid.uuid4()), "async": "true"}
        status, answer = self._ask("POST", STATEMENTS, params=about, json=body)
        self._running, wait = answer["statementHandle"], 0.1
        while status == 202:
            self._wait(wait)
            wait = min(wait * 1.5, 3)
            status, answer = self._ask("GET", f"{STATEMENTS}/{self._running}")
        self._running = None
        return answer

    def _pages(self, answer: dict) -> Iterator[list[list]]:
        yield answer["data"]
        parts = answer["resultSetMetaData"].get("partitionInfo") or []
        for number in range(1, len(parts)):
            self._wait(0)
            path = f"{STATEMENTS}/{answer['statementHandle']}"
            yield self._ask("GET", path, params={"partition": number})[1]["data"]

    def tables(self) -> list[dict]:
        try:
            rows = self._show(f"SHOW OBJECTS IN DATABASE {_quote(self.database)} LIMIT {MAX_TABLES}")
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error
        found = sorted(
            (row["schema_name"], row["name"], "VIEW" in (row.get("kind") or ""))
            for row in rows
            if row["schema_name"] != "INFORMATION_SCHEMA"
        )
        return [make_table_entry(self, schema, name, view) for schema, name, view in found]

    def place(self, table: dict) -> str:
        return ".".join(map(_quote, (self.database, table["schema"], table["name"])))

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return pa.concat_tables(self.read(f"{table['sql']} LIMIT {count}"))

    def columns(self, table: dict) -> list[dict]:
        try:
            rows = self._show(f"DESCRIBE TABLE {self.place(table)}")
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error
        return see_columns(
            (row["name"], _name_of(row["type"]), row.get("primary key") == "Y")
            for row in rows
            if row.get("kind", "COLUMN") == "COLUMN"
        )

    def since(self, query: str, column: str, value) -> str:
        value = written(value, "'{}'::TIMESTAMP_NTZ", "'{} +00:00'::TIMESTAMP_TZ", "DATE '{}'")
        return rows_since(query, _quote(column), value)

    def read(self, query: str) -> Iterator[pa.Table]:
        try:
            # Snowflake has no read-only sessions. It runs one statement at a time, and only a
            # SELECT fits between these brackets.
            query = query.strip().rstrip(";")
            answer = self._run(f"SELECT * FROM (\n{query}\n) AS lakedojo_query")
            columns = answer["resultSetMetaData"]["rowType"]
            kinds = [_type(column) for column in columns]
            schema = make_schema((c["name"], kind) for c, (kind, _) in zip(columns, kinds, strict=True))
            yield make_table([], schema)
            yield from tables_of(self._pages(answer), schema, [read for _, read in kinds])
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error


def _name_of(kind: str) -> str:
    """NUMBER(38,0) becomes numeric."""
    if "COLLATE" in kind.upper():
        return "text with its own order"  # There, A and a can be the same.
    short = kind.split("(")[0].strip().lower()
    return NAMES.get(short, short)


def _type(column: dict) -> tuple[pa.DataType, type]:
    kind = column["type"].lower()
    if kind == "fixed":
        digits, scale = column.get("precision") or 38, column.get("scale") or 0
        if scale == 0 and digits <= 18:
            return pa.int64(), lambda value: int(Decimal(value))
        return pa.decimal128(digits, scale), Decimal
    return TYPES.get(kind, (pa.string(), str))
