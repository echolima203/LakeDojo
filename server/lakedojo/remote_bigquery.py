"""Reads from Google BigQuery.

Google charges for the bytes that a query reads: whole columns, also with a LIMIT. The lists of
tables and columns are free, and so is a look at the first rows of a table.

The fields of a connection mean: host is Google's own address, database is the project, username
is the email of a service account and password is its key.
"""

import base64
import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import quote

import pyarrow as pa

from . import google_account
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
from .remote_web import ERRORS, WebSession, as_json, from_micros, open_web, tables_of, with_zone

if TYPE_CHECKING:
    from .remote import Remote

SCOPE = "https://www.googleapis.com/auth/bigquery"
MAX_TABLES = 20_000
"""Every thousand is a question of its own."""
PAGE = 10_000
MICROS = {"formatOptions.useInt64Timestamp": "true"}

# Everything else arrives as text: times of a day, places on a map, ranges and JSON.
TYPES = {
    "INTEGER": (pa.int64(), int),
    "FLOAT": (pa.float64(), float),
    "BOOLEAN": (pa.bool_(), lambda value: str(value).lower() == "true"),
    "DATE": (pa.date32(), date.fromisoformat),
    "DATETIME": (pa.timestamp("us"), datetime.fromisoformat),
    "TIMESTAMP": (pa.timestamp("us", tz="UTC"), lambda value: with_zone(from_micros(value))),
    "BYTES": (pa.binary(), base64.b64decode),
}
SAME = {"INT64": "INTEGER", "FLOAT64": "FLOAT", "BOOL": "BOOLEAN", "STRUCT": "RECORD"}
# The usual names of what BigQuery calls something else.
NAMES = {"INTEGER": "bigint", "FLOAT": "double"}


def connect(remote: "Remote", minutes: float) -> "Session":
    # Only the tests use a service without encryption.
    scheme = "http" if remote.encryption == "none" else "https"
    address = f"{scheme}://{remote.host}" + ("" if remote.port == 443 else f":{remote.port}")
    session = Session(remote.name, address, remote.database.strip(), minutes)
    return open_web(
        session, remote.host, remote.port, lambda: session.sign_in(remote.password, remote.username)
    )


def _quote(name: str) -> str:
    # No name can have such a quote in it.
    return "`" + name.replace("\\", "").replace("`", "") + "`"


DIALECT = Dialect(
    _quote,
    {"date": "DATE '{}'", "datetime": "DATETIME '{}'", "timestamp": "TIMESTAMP '{}+00:00'"},
    zoned=frozenset(["timestamp"]),
    same_texts=True,
)


class Session(WebSession):
    service = "BigQuery"
    dialect = DIALECT

    def __init__(self, name: str, address: str, project: str, minutes: float) -> None:
        super().__init__(name, address, {})
        self.project, self.minutes = project, minutes
        self.base = f"/bigquery/v2/projects/{quote(project, safe='')}"
        self._where: dict[str, str] = {}
        """The part of the world where the query runs that goes on now."""

    def sign_in(self, key: str, account: str) -> None:
        reply = self.web.post(google_account.TOKEN, data=google_account.sign_in_form(key, account, SCOPE))
        if not reply.is_success:
            raise RemoteError("Google doesn't accept this key. It may have been deleted.")
        self.web.headers["authorization"] = f"Bearer {reply.json()['access_token']}"
        self._ask("GET", "/datasets", params={"maxResults": 1})

    def _ask(self, method: str, path: str, **more) -> dict:
        reply = self.web.request(method, self.base + path, **more)
        if reply.is_success:
            return reply.json()
        try:
            problem = str(reply.json()["error"]["message"])
        except (ValueError, LookupError, TypeError):
            problem = ""
        raise RemoteError(problem or f"BigQuery gave an error ({reply.status_code}).")

    def _end(self, running: str) -> None:
        self._ask("POST", f"/jobs/{quote(running, safe='')}/cancel", params=self._where, timeout=10)

    def _list(self, path: str, name: str) -> Iterator[dict]:
        page = {"maxResults": 1000}
        while True:
            self._wait(0)
            answer = self._ask("GET", path, params=page)
            yield from answer.get(name, [])
            if not (token := answer.get("nextPageToken")):
                return
            page["pageToken"] = token

    def tables(self) -> list[dict]:
        found = []
        try:
            for one in self._list("/datasets", "datasets"):
                dataset = one["datasetReference"]["datasetId"]
                for table in self._list(f"/datasets/{quote(dataset, safe='')}/tables", "tables"):
                    kind = table.get("type", "TABLE")
                    if kind != "MODEL":
                        found.append((dataset, table["tableReference"]["tableId"], kind != "TABLE"))
                if len(found) >= MAX_TABLES:
                    break
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error
        return [
            make_table_entry(self, schema, name, view) for schema, name, view in sorted(found)[:MAX_TABLES]
        ]

    def place(self, table: dict) -> str:
        return ".".join(map(_quote, (self.project, table["schema"], table["name"])))

    def _about(self, table: dict) -> dict:
        schema, name = (quote(table[part], safe="") for part in ("schema", "name"))
        return self._ask("GET", f"/datasets/{schema}/tables/{name}")

    def first_rows(self, table: dict, count: int) -> pa.Table:
        if table["view"]:
            return pa.concat_tables(self.read(f"{table['sql']} LIMIT {count}"))
        # This way costs nothing.
        try:
            about = self._about(table)
            schema, name = (quote(table[part], safe="") for part in ("schema", "name"))
            path = f"/datasets/{schema}/tables/{name}/data"
            rows = self._ask("GET", path, params={"maxResults": count, **MICROS}).get("rows", [])
            return pa.concat_tables(_tables(about["schema"], iter([rows])))
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error

    def columns(self, table: dict) -> list[dict]:
        try:
            about = self._about(table)
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error
        keys = about.get("tableConstraints", {}).get("primaryKey", {}).get("columns", [])
        return see_columns(
            (field["name"], _name_of(field), field["name"] in keys)
            for field in about.get("schema", {}).get("fields", [])
        )

    def since(self, query: str, column: str, value) -> str:
        value = written(value, "DATETIME '{}'", "TIMESTAMP '{}+00:00'", "DATE '{}'")
        return rows_since(query, _quote(column), value)

    def read(self, query: str) -> Iterator[pa.Table]:
        try:
            query = f"SELECT * FROM (\n{query.strip().rstrip(';')}\n) AS lakedojo_query"
            self._check(query)
            answer = self._run(query)
            yield from _tables(answer["schema"], self._pages(answer))
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error

    def _check(self, query: str) -> None:
        """Lets only a SELECT through. BigQuery would run several statements, and any kind.

        This only plans the query, which is free.
        """
        body = {"configuration": {"dryRun": True, "query": {"query": query, "useLegacySql": False}}}
        about = self._ask("POST", "/jobs", json=body)["statistics"]["query"]
        if about["statementType"] != "SELECT":
            raise RemoteError("Only one SELECT can be used here.")

    def _run(self, query: str) -> dict:
        body = {
            "query": query,
            "useLegacySql": False,
            "maxResults": PAGE,
            # A short wait, so that Stop works soon.
            "timeoutMs": 1000,
            "jobTimeoutMs": str(int(self.minutes * 60_000)),
            "formatOptions": {"useInt64Timestamp": True},
        }
        answer = self._ask("POST", "/queries", json=body)
        job = answer["jobReference"]
        self._running = job["jobId"]
        self._where = {"location": job["location"]} if job.get("location") else {}
        while not answer["jobComplete"]:
            self._wait(0)
            answer = self._results(self._running, {"timeoutMs": 1000})
        self._running = None
        return answer | {"jobReference": job}

    def _results(self, job: str, more: dict) -> dict:
        about = {"maxResults": PAGE, **MICROS, **self._where, **more}
        return self._ask("GET", f"/queries/{quote(job, safe='')}", params=about)

    def _pages(self, answer: dict) -> Iterator[list[dict]]:
        job = answer["jobReference"]["jobId"]
        yield answer.get("rows", [])
        while token := answer.get("pageToken"):
            self._wait(0)
            answer = self._results(job, {"pageToken": token})
            yield answer.get("rows", [])


def _tables(about: dict, pages: Iterator[list[dict]]) -> Iterator[pa.Table]:
    fields = about.get("fields", [])
    kinds = [_type(field) for field in fields]
    schema = make_schema((f["name"], kind) for f, (kind, _) in zip(fields, kinds, strict=True))
    yield make_table([], schema)
    rows = ([[cell["v"] for cell in row["f"]] for row in page] for page in pages)
    yield from tables_of(rows, schema, [read for _, read in kinds])


def _kind(field: dict) -> str:
    return SAME.get(field["type"], field["type"])


def _name_of(field: dict) -> str:
    if field.get("mode") == "REPEATED":
        return "array"
    if field.get("collation"):
        return "text with its own order"  # There, A and a can be the same.
    return NAMES.get(_kind(field), _kind(field).lower())


def _type(field: dict) -> tuple[pa.DataType, type]:
    kind = _kind(field)
    if field.get("mode") == "REPEATED" or kind == "RECORD":
        return pa.string(), lambda value: as_json(_plain(value, field))
    if kind in ("NUMERIC", "BIGNUMERIC"):
        usual = (38, 9) if kind == "NUMERIC" else (76, 38)
        digits = int(field.get("precision") or usual[0])
        scale = int(field.get("scale") or (0 if field.get("precision") else usual[1]))
        return (pa.decimal128(digits, scale), Decimal) if digits <= 38 else (pa.float64(), float)
    return TYPES.get(kind, (pa.string(), str))


def _plain(value, field: dict):
    """A list or a record as people would write it. BigQuery packs every value in it once more."""
    if value is None:
        return None
    if field.get("mode") == "REPEATED":
        return [_plain(one["v"], {**field, "mode": "NULLABLE"}) for one in value]
    kind = _kind(field)
    if kind == "RECORD":
        return {
            inner["name"]: _plain(cell["v"], inner)
            for inner, cell in zip(field["fields"], value["f"], strict=True)
        }
    if kind == "TIMESTAMP":
        return with_zone(from_micros(value)).isoformat()
    if kind in ("INTEGER", "BOOLEAN"):
        return TYPES[kind][1](value)
    if kind == "FLOAT" and re.fullmatch(r"[-+.\deE]+", str(value)):
        return float(value)
    return value
