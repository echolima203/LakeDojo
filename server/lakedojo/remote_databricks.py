"""Reads from Databricks, through one of its SQL warehouses.

A query starts the warehouse, and Databricks charges for the time that it runs. The list of tables
comes from Unity Catalog, which needs no warehouse.

The fields of a connection mean: host is the address of the workspace, database is the catalog,
username is the HTTP path of the warehouse and password is an access token.
"""

import re
import threading
from collections.abc import Iterator
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx2
import pyarrow as pa

from .outside import Dialect
from .remote_base import (
    CONNECT_SECONDS,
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

ERRORS = (httpx2.HTTPError, pa.ArrowException, OSError, ValueError, KeyError)
WAREHOUSE = re.compile(r"(?:/?sql/1\.0/(?:warehouses|endpoints)/)?([0-9a-zA-Z_-]+)/?")
MAX_TABLES = 20_000
"""Every thousand is a question of its own."""
# Texts, names and comments, which can hold a semicolon.
QUOTED = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`[^`]*`|--[^\n]*|/\*.*?\*/""",
    re.DOTALL,
)

# Everything else arrives as text: arrays, maps, structs, variants and intervals.
TYPES = {
    "BOOLEAN": pa.bool_(),
    "TINYINT": pa.int32(),
    "SMALLINT": pa.int32(),
    "INT": pa.int32(),
    "BIGINT": pa.int64(),
    "FLOAT": pa.float64(),
    "DOUBLE": pa.float64(),
    "DATE": pa.date32(),
    "TIMESTAMP": pa.timestamp("us", tz="UTC"),
    "TIMESTAMP_NTZ": pa.timestamp("us"),
    "BINARY": pa.binary(),
}


def connect(remote: "Remote", minutes: float) -> "Session":
    host = re.sub(r"^https?://", "", remote.host.strip()).split("/")[0]
    warehouse = WAREHOUSE.fullmatch(remote.username.strip())
    if not warehouse:
        raise ConnectionError(
            "This is not the HTTP path of a SQL warehouse. It looks like /sql/1.0/warehouses/1234567890abcd."
        )
    # Only the tests use a service without encryption.
    scheme = "http" if remote.encryption == "none" else "https"
    address = f"{scheme}://{host}" if remote.port == 443 else f"{scheme}://{host}:{remote.port}"
    session = Session(remote.name, address, remote.password.strip(), warehouse[1], remote.database.strip())
    try:
        session.check_warehouse()
    except (RemoteError, *ERRORS) as error:
        session.close()
        if isinstance(error, httpx2.ConnectError):
            # For a name with two addresses, its error is often about the one that never works.
            try:
                reach(host, remote.port)
            except OSError as better:
                raise ConnectionError(_message(better)) from None
        raise ConnectionError(_message(error)) from None
    return session


def _quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


DIALECT = Dialect(
    _quote,
    {"date": "DATE '{}'", "timestamp": "TIMESTAMP '{}+00:00'", "timestamp_ntz": "TIMESTAMP_NTZ '{}'"},
    zoned=frozenset(["timestamp"]),
    same_texts=True,
)


class Session:
    dialect = DIALECT

    def __init__(self, name: str, address: str, token: str, warehouse: str, catalog: str) -> None:
        self.name, self.warehouse, self.catalog = name, warehouse, catalog
        timeout = httpx2.Timeout(CONNECT_SECONDS, read=60)
        self.api = httpx2.Client(
            base_url=address,
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}", "User-Agent": "LakeDojo"},
        )
        # Results come straight from the cloud's storage, which must not see the token.
        self.storage = httpx2.Client(timeout=timeout)
        self._stop = threading.Event()
        self._running: str | None = None

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        if self._running:
            # Otherwise it goes on there, and costs money.
            try:
                self.api.post(f"/api/2.0/sql/statements/{self._running}/cancel", timeout=10)
            except ERRORS:
                pass  # Databricks ends it by itself when nobody asks for the result.
        self.close()

    def close(self) -> None:
        self.api.close()
        self.storage.close()

    def cancel(self) -> None:
        self._stop.set()

    def _ask(self, method: str, path: str, **more) -> dict:
        reply = self.api.request(method, path, **more)
        if reply.is_success:
            return reply.json()
        try:
            problem = str(reply.json().get("message") or "")
        except (ValueError, AttributeError):
            problem = ""
        if reply.status_code == 401:
            raise RemoteError("Databricks doesn't accept this access token. It may have ended.")
        if not problem:
            problem = (
                "This address is not a Databricks workspace."
                if reply.status_code in (301, 302, 303, 307, 308, 404)
                else f"Databricks gave an error ({reply.status_code})."
            )
        raise RemoteError(problem)

    def check_warehouse(self) -> None:
        """Asks whether it exists. This doesn't start it."""
        self._ask("GET", f"/api/2.0/sql/warehouses/{self.warehouse}")

    def tables(self) -> list[dict]:
        found, page = [], {}
        try:
            while True:
                about = {"catalog_name": self.catalog, "max_results": 0, **page}
                answer = self._ask("GET", "/api/2.1/unity-catalog/table-summaries", params=about)
                for table in answer.get("tables", []):
                    _, schema, name = table["full_name"].split(".", 2)
                    # A metric view only answers questions of its own kind.
                    if schema != "information_schema" and table.get("table_type") != "METRIC_VIEW":
                        found.append((schema, name, "VIEW" in table.get("table_type", "")))
                # A page can be empty while there are more.
                if not (token := answer.get("next_page_token")) or len(found) >= MAX_TABLES:
                    break
                page = {"page_token": token}
        except RemoteError as error:
            raise self._error(error) from error
        except ERRORS as error:
            raise self._error(error) from error
        return [
            make_table_entry(self, schema, name, view) for schema, name, view in sorted(found)[:MAX_TABLES]
        ]

    def place(self, table: dict) -> str:
        return f"{_quote(self.catalog)}.{_quote(table['schema'])}.{_quote(table['name'])}"

    def first_rows(self, table: dict, count: int) -> pa.Table:
        parts = list(self.read(f"{table['sql']} LIMIT {count}"))
        return pa.concat_tables(parts)

    def columns(self, table: dict) -> list[dict]:
        place = quote(f"{self.catalog}.{table['schema']}.{table['name']}", safe="")
        try:
            about = self._ask("GET", f"/api/2.1/unity-catalog/tables/{place}")
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error
        keys = [
            name
            for rule in about.get("table_constraints") or []
            for name in rule.get("primary_key_constraint", {}).get("child_columns", [])
        ]
        return see_columns(
            (column["name"], column.get("type_name", ""), column["name"] in keys)
            for column in about.get("columns", [])
        )

    def since(self, query: str, column: str, value) -> str:
        value = written(value, "TIMESTAMP_NTZ '{}'", "TIMESTAMP '{}+00:00'", "DATE '{}'")
        return rows_since(query, _quote(column), value)

    def read(self, query: str) -> Iterator[pa.Table]:
        try:
            # Databricks has no read-only sessions. It runs one statement at a time, and only a
            # SELECT fits between these brackets.
            query = query.strip().rstrip(";")
            if ";" in QUOTED.sub("", query):
                raise RemoteError("Only one SELECT can be used here.")
            answer = self._run(f"SELECT * FROM (\n{query}\n) AS lakedojo_query")
            about = answer["manifest"]
            kinds = [_type(column) for column in about["schema"].get("columns", [])]
            names = [column["name"] for column in about["schema"].get("columns", [])]
            schema = make_schema(zip(names, kinds, strict=True))
            yield make_table([], schema)
            links = answer.get("result", {}).get("external_links", [])
            while links:
                following = None
                for link in links:
                    yield _fit(self._download(link["external_link"]), schema)
                    following = link.get("next_chunk_index")
                links = []
                if following is not None:
                    # Links work for some minutes only, so each is asked for when it is needed.
                    path = f"/api/2.0/sql/statements/{answer['statement_id']}/result/chunks/{following}"
                    links = self._ask("GET", path)["external_links"]
            if about.get("truncated"):
                raise RemoteError("This result is too large for Databricks to hand over in one piece.")
        except RemoteError as error:
            raise self._error(error) from error
        except ERRORS as error:
            raise self._error(error) from error

    def _run(self, statement: str) -> dict:
        body = {
            "warehouse_id": self.warehouse,
            "catalog": self.catalog,
            "statement": statement,
            "disposition": "EXTERNAL_LINKS",
            "format": "ARROW_STREAM",
            "wait_timeout": "0s",
        }
        answer = self._ask("POST", "/api/2.0/sql/statements", json=body)
        self._running, wait = answer["statement_id"], 0.2
        while (state := answer["status"]["state"]) in ("PENDING", "RUNNING"):
            # A warehouse that sleeps can need some minutes to start.
            if self._stop.wait(wait):
                raise RemoteError("Stopped.")
            wait = min(wait * 1.5, 3)
            answer = self._ask("GET", f"/api/2.0/sql/statements/{self._running}")
        self._running = None
        if state != "SUCCEEDED":
            raise RemoteError(
                answer["status"].get("error", {}).get("message") or f"Databricks says: {state}."
            )
        return answer

    def _download(self, link: str) -> pa.Table:
        parts = []
        with self.storage.stream("GET", link) as reply:
            if not reply.is_success:
                raise RemoteError(f"The result could not be downloaded from the cloud ({reply.status_code}).")
            for part in reply.iter_bytes(2**20):
                if self._stop.is_set():
                    raise RemoteError("Stopped.")
                parts.append(part)
        return pa.ipc.open_stream(b"".join(parts)).read_all()

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {_message(error)}")


def _message(error: Exception) -> str:
    if isinstance(error, KeyError):
        return "Databricks gave an answer that LakeDojo doesn't understand."
    return str(error).strip() or type(error).__name__


def _type(column: dict) -> pa.DataType:
    text = column.get("type_text", "").upper()
    if decimal := re.fullmatch(r"DECIMAL\((\d+),\s*(-?\d+)\)", text):
        return pa.decimal128(int(decimal[1]), int(decimal[2]))
    return TYPES.get(text, pa.string())


def _fit(data: pa.Table, schema: pa.Schema) -> pa.Table:
    columns = []
    for column, kind in zip(data.columns, schema.types, strict=True):
        if column.type != kind:
            if pa.types.is_string(kind):
                rows = [(value,) for value in column.to_pylist()]
                column = make_table(rows, pa.schema([pa.field("text", kind)])).column(0)
            else:
                column = column.cast(kind)
        columns.append(column)
    return pa.table(columns, schema=schema)
