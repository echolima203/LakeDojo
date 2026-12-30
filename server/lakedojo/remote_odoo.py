"""Reads from Odoo through its own interface, so it also works where nobody can reach the database.

Odoo 19 and newer have one that takes an API key (JSON-2). Older ones also want the name of the
database and of the user (JSON-RPC). LakeDojo only calls what is in READS there, and none of that
changes anything.

Each model is a table with the name that it has in Odoo's own database: account.move is
public.account_move. Its columns are the fields that Odoo stores, without files and without the lists
that only repeat what another table says. A link to another record gives two columns: partner_id has
its id, and partner_id_name the name that Odoo shows.

A query here is a plain SELECT on one table. Odoo gets as much of the WHERE as is safe, which may let
too many rows through but never too few. DuckDB then checks the whole WHERE on every page of rows.
"""

import json
import operator
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import duckdb
import httpx2
import pyarrow as pa

from .lake import quote
from .outside import DAY, MOMENT, Condition, Dialect, _conditions
from .remote_base import RemoteError, make_schema, make_table_entry, rows_since, see_columns, written
from .remote_web import ERRORS, WebSession, as_json, open_web, tables_of

if TYPE_CHECKING:
    from .remote import Remote

SCHEMA = "public"
READS = {"context_get", "get_available_models", "fields_get", "search_count", "search_read"}
PAGE = 2000
FIRST_PAGE = 200
TRIES = 5
SHORT_PAGES = {"mail.message"}
"""Odoo takes messages out of a page when the user may not see them, so a short one isn't the last."""

NUMBER = (pa.int64(), int)
TEXT = (pa.string(), str)
TYPES = {
    "integer": NUMBER,
    "many2one_reference": NUMBER,
    "many2one": NUMBER,
    "float": (pa.float64(), float),
    "monetary": (pa.float64(), float),
    "boolean": (pa.bool_(), bool),
    "date": (pa.date32(), lambda value: datetime.fromisoformat(value).date()),
    "datetime": (pa.timestamp("us"), datetime.fromisoformat),
    "char": TEXT,
    "text": TEXT,
    "html": TEXT,
    "selection": TEXT,
    "reference": TEXT,
}
"""Everything else becomes JSON."""
LEFT_OUT = {"binary", "image", "one2many", "properties_definition"}
NAMES = {
    "integer": "bigint",
    "many2one_reference": "bigint",
    "many2one": "bigint",
    "float": "double",
    "monetary": "double",
    "char": "varchar",
    "selection": "varchar",
    "datetime": "timestamp",
}
# Where Odoo has nothing, it says 0 for these.
NEVER_EMPTY = {"integer", "float", "monetary"}
CAN_BE_EMPTY = {"many2one", "date", "datetime", "char", "text", "selection"}
COMPARE = {
    "=": operator.eq, "<>": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt,
    ">=": operator.ge, "IN": lambda value, several: value in several,
}  # fmt: skip

ONLY = (
    "Here you can only write SELECT columns FROM table WHERE ... LIMIT ... for one table of Odoo. For "
    "totals, joins and everything else, write the table as {}.public.sale_order in your own SQL."
)

DIALECT = Dialect(
    quote,
    {"date": "DATE '{}'", "timestamp": "TIMESTAMP '{}'"},
    # The page of rows is checked here, so every condition can go along.
    same_texts=True,
    texts_in_order=True,
)


def connect(remote: "Remote", minutes: float) -> "Session":
    secure = remote.encryption != "none"
    usual = remote.port == (443 if secure else 80)
    address = f"http{'s' if secure else ''}://{remote.host}" + ("" if usual else f":{remote.port}")
    session = Session(remote.name, address, remote, minutes)
    return open_web(session, remote.host, remote.port, session.sign_in)


@dataclass
class _Column:
    name: str
    type: str
    """The type that Odoo gives to the field."""
    source: str
    """The field that it comes from."""
    pushed: bool = False
    """Whether Odoo can look for it."""
    is_name: bool = False


@dataclass
class _Plan:
    schema: str
    table: str
    sql: str
    """What to run on every page of rows, which stands there as lakedojo_page."""
    counts: bool = False
    names: set[str] | None = None
    """The columns that it needs, in lower case. None is for all."""
    where: list[dict] = field(default_factory=list)
    limit: int | None = None


class Session(WebSession):
    service = "Odoo"
    dialect = DIALECT

    def __init__(self, name: str, address: str, remote: "Remote", minutes: float) -> None:
        super().__init__(name, address, {})
        self._user, self._key = remote.username, remote.password
        self._database = remote.database.strip()
        if not self._database and remote.host.lower().endswith(".odoo.com"):
            self._database = remote.host.split(".")[0].lower()
        self._until = time.monotonic() + minutes * 60
        self._uid: int | None = None
        """Only the older interface needs it."""
        self._language: dict = {}
        self._tables: dict[str, str] | None = None
        self._fields: dict[str, list[_Column]] = {}
        self.con = duckdb.connect(config={"enable_external_access": "false"})
        self.con.execute("SET TimeZone = 'UTC'")
        self.con.execute("SET lock_configuration = true")

    def close(self) -> None:
        super().close()
        self.con.close()

    # The two interfaces

    def sign_in(self) -> None:
        reply = self._post("/json/2/res.users/context_get", {}, self._bearer())
        if reply.is_redirect:
            there = reply.request.url.join(reply.headers["location"])
            if (there.scheme, there.netloc) != (reply.request.url.scheme, reply.request.url.netloc):
                where = f"{there.scheme}://{there.netloc.decode()}"
                raise RemoteError(f"This address sends LakeDojo on to {where}. Enter that one instead.")
        # Odoo 18 sends an address that it doesn't know to the page where people sign in.
        if reply.status_code == 404 or reply.is_redirect:
            self._sign_in_older()
            about = self._ask("res.users", "context_get")
        else:
            about = self._read(reply)
        self._language = {"lang": about["lang"]} if about.get("lang") else {}

    def _bearer(self) -> dict[str, str]:
        more = {"X-Odoo-Database": self._database} if self._database else {}
        return {"Authorization": f"Bearer {self._key}", **more}

    def _sign_in_older(self) -> None:
        try:
            version = self._older("common", "version", [])["server_version_info"][0]
        except (ValueError, LookupError, TypeError):
            raise RemoteError("What answers at this address is not Odoo.") from None
        except RemoteError as error:
            raise RemoteError(f"This address doesn't answer as Odoo does. {error}") from None
        if isinstance(version, int) and version >= 19:
            # It has the newer interface, but didn't know which database this is for.
            raise RemoteError(self._which_database())
        if not self._database:
            raise RemoteError("Enter the name of the database. Odoo needs it before version 19.")
        try:
            uid = self._older("common", "authenticate", [self._database, self._user, self._key, {}])
        except RemoteError as error:
            raise RemoteError(self._which_database() if "does not exist" in str(error) else error) from None
        if not uid:
            raise RemoteError("Odoo doesn't accept this user and API key. The key may have expired.")
        self._uid = uid

    def _which_database(self) -> str:
        if self._database:
            return f'Odoo has no database "{self._database}" at this address.'
        return "This Odoo has several databases, or none. Enter the name of the one to read."

    def _older(self, service: str, method: str, args: list):
        body = {"jsonrpc": "2.0", "method": "call", "id": 1}
        body["params"] = {"service": service, "method": method, "args": args}
        reply = self._post("/jsonrpc", body, {})
        if not reply.is_success:
            raise RemoteError(f"It gave the error {reply.status_code}.")
        answer = reply.json()
        if problem := answer.get("error"):
            data = problem.get("data") or {}
            raise RemoteError(_short(data.get("message") or problem.get("message")))
        return answer.get("result")

    def _ask(self, model: str, method: str, **values):
        """Calls one of the methods that only read."""
        if method not in READS:
            raise ValueError(f"LakeDojo never calls {method}.")
        if method in ("search_read", "search_count"):
            # Odoo hides archived records, unless one asks for them.
            values["context"] = {**self._language, "active_test": False}
        if self._uid:
            args = [self._database, self._uid, self._key, model, method, [], values]
            return self._older("object", "execute_kw", args)
        return self._read(self._post(f"/json/2/{model}/{method}", values, self._bearer()))

    def _read(self, reply: httpx2.Response):
        if reply.is_success:
            return reply.json()
        if reply.status_code == 401:
            raise RemoteError("Odoo doesn't accept this API key. It may have expired.")
        try:
            said = _short(reply.json()["message"])
        except (ValueError, LookupError, TypeError):
            said = ""
        raise RemoteError(said or f"Odoo gave an error ({reply.status_code}).")

    def _post(self, path: str, body: dict, headers: dict[str, str]) -> httpx2.Response:
        for attempt in range(1, TRIES + 1):
            self._wait(0)
            if time.monotonic() > self._until:
                raise RemoteError("It took too long.")
            reply = self.web.post(path, json=body, headers=headers)
            if reply.status_code not in (429, 502, 503, 504) or attempt == TRIES:
                break
            asked = reply.headers.get("retry-after", "")
            self._wait(min(int(asked) if asked.isdecimal() else 2**attempt, 60))
        return reply

    # What is there

    def _models(self) -> dict[str, str]:
        """The model behind each table that this user may read."""
        if self._tables is None:
            self._tables = {}
            for model in sorted(one["model"] for one in self._ask("ir.model", "get_available_models")):
                # The rare second one with the same name keeps its dots.
                name = _table_name(model)
                self._tables[model if name in self._tables else name] = model
        return self._tables

    def tables(self) -> list[dict]:
        try:
            return [make_table_entry(self, SCHEMA, name, False) for name in sorted(self._models())]
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error

    def place(self, table: dict) -> str:
        return f"{quote(table['schema'])}.{quote(table['name'])}"

    def _columns_of(self, model: str) -> list[_Column]:
        if model in self._fields:
            return self._fields[model]
        attributes = ["type", "store", "company_dependent"]
        fields = self._ask(model, "fields_get", attributes=attributes)
        found = [_Column("id", "integer", "id", True)]
        for name, about in fields.items():
            kind = about["type"]
            if name == "id" or kind in LEFT_OUT or not (about.get("store") or about.get("company_dependent")):
                continue
            found.append(_Column(name, kind, name, not about.get("company_dependent")))
            if kind == "many2one" and f"{name}_name" not in fields:
                found.append(_Column(f"{name}_name", "char", name, is_name=True))
        self._fields[model] = found
        return found

    def columns(self, table: dict) -> list[dict]:
        try:
            if table["schema"] != SCHEMA or not (model := self._models().get(table["name"])):
                return []
            return see_columns(
                (one.name, NAMES.get(one.type, one.type if one.type in TYPES else "json"), one.name == "id")
                for one in self._columns_of(model)
            )
        except (RemoteError, *ERRORS) as error:
            raise self._error(error) from error

    # Reading

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return pa.concat_tables(self.read(f"{table['sql']} LIMIT {count}"))

    def since(self, query: str, column: str, value) -> str:
        return rows_since(
            query, quote(column), written(value, "TIMESTAMP '{}'", "TIMESTAMP '{}'", "DATE '{}'")
        )

    def read(self, query: str) -> Iterator[pa.Table]:
        try:
            plan = self._understand(query)
            if plan.schema.lower() != SCHEMA or not (model := self._models().get(plan.table.lower())):
                raise RemoteError(f"There is no table {plan.table}, or this user can't read it.")
            if plan.counts:
                yield pa.table({"n": pa.array([self._ask(model, "search_count", domain=[])], pa.int64())})
                return
            all_columns = self._columns_of(model)
            columns = [one for one in all_columns if plan.names is None or one.name.lower() in plan.names]
            columns = columns or all_columns[:1]
            schema = make_schema((one.name, TYPES.get(one.type, TEXT)[0]) for one in columns)
            yield self._look(plan, schema.empty_table())
            domain = _all_of(
                _domain(node, {one.name.lower(): one for one in all_columns}) for node in plan.where
            )
            left = plan.limit
            for rows in self._pages(model, columns, domain or [], plan):
                readers = [_reader(one) for one in columns]
                [page] = tables_of(iter([rows]), schema, readers)
                page = self._look(plan, page)
                if left is not None:
                    page = page.slice(0, left)
                    left -= page.num_rows
                yield page
                if left == 0:
                    return
        except (RemoteError, duckdb.Error, *ERRORS) as error:
            raise self._error(error) from error

    def _look(self, plan: _Plan, page: pa.Table) -> pa.Table:
        self.con.register("lakedojo_page", page)
        return self.con.sql(plan.sql).to_arrow_table()

    def _pages(self, model: str, columns: list[_Column], domain: list, plan: _Plan) -> Iterator[list[list]]:
        """Each page starts after the last id, so that changes in Odoo don't shift the rows."""
        fields = list(dict.fromkeys(["id", *(one.source for one in columns)]))
        # Without this, Odoo doesn't have to work out the names.
        more = {} if any(one.is_name for one in columns) else {"load": ""}
        size = PAGE if plan.limit is None else min(PAGE, max(plan.limit, FIRST_PAGE if plan.where else 1))
        after: list = []
        while True:
            rows = self._ask(
                model, "search_read", domain=domain + after, fields=fields, limit=size, order="id", **more
            )
            if rows:
                yield [[_value(row[one.source], one) for one in columns] for row in rows]
            if not rows or (len(rows) < size and model not in SHORT_PAGES):
                return
            after = [["id", ">", rows[-1]["id"]]]
            size = min(PAGE, size * 4)

    def _understand(self, query: str) -> _Plan:
        text = self.con.execute("SELECT json_serialize_sql(?)", [query.strip().rstrip(";")]).fetchall()[0][0]
        parsed = json.loads(text)
        if parsed["error"] or len(parsed["statements"]) != 1:
            said = parsed.get("error_message", "")
            raise RemoteError(f"{said + ' ' if said else ''}{ONLY.format(self.name)}")
        try:
            plan = _plan(parsed["statements"][0]["node"], top=True)
        except LookupError:
            raise RemoteError(ONLY.format(self.name)) from None
        if not plan.counts:
            text = json.dumps(parsed)
            plan.sql = self.con.execute("SELECT json_deserialize_sql(?::JSON)", [text]).fetchall()[0][0]
        return plan


def _table_name(model: str) -> str:
    return model.replace(".", "_").lower()


def _short(said) -> str:
    return re.sub(r"\s+", " ", str(said or "")).strip()[:300]


# Rows


def _value(value, column: _Column):
    """Odoo says False where a field has nothing."""
    if column.type != "boolean" and value is False:
        return 0 if column.type in NEVER_EMPTY else None
    if isinstance(value, list) and (column.is_name or column.type == "many2one"):
        return value[1 if column.is_name else 0]
    return value


def _reader(column: _Column):
    return TYPES[column.type][1] if column.type in TYPES else as_json


# The query


def _plan(node: dict, top: bool = False) -> _Plan:
    """Raises a LookupError for everything but a plain SELECT. Also puts the page in the place of the
    table, and takes the LIMIT away."""
    if node["type"] != "SELECT_NODE" or node["cte_map"]["map"]:
        raise LookupError
    if any(node[part] for part in ("group_expressions", "group_sets", "having", "qualify", "sample")):
        raise LookupError
    if node["aggregate_handling"] != "STANDARD_HANDLING":
        raise LookupError
    chosen, where, limit = node["select_list"], node["where_clause"], _limit(node["modifiers"])
    if limit is not None and not top:
        raise LookupError
    source = node["from_table"]
    if source.get("sample"):
        raise LookupError
    if source["type"] == "SUBQUERY" and not source["column_name_alias"]:
        plan = _plan(source["subquery"]["node"])
        if plan.counts:
            raise LookupError
    elif source["type"] == "BASE_TABLE" and not source["column_name_alias"] and not source["at_clause"]:
        path = source["qualified_name"]["path"]
        if len(path) > 2:
            raise LookupError
        plan = _Plan(path[0] if len(path) == 2 else SCHEMA, path[-1], "", names=set())
        source["alias"] = source["alias"] or path[-1]
        source["qualified_name"]["path"] = ["lakedojo_page"]
        if len(chosen) == 1 and chosen[0].get("function_name") == "count_star":
            if where or limit is not None:
                raise LookupError
            plan.counts = True
            return plan
        if any(one.get("class") == "STAR" for one in _every([chosen, where])):
            plan.names = None
    else:
        raise LookupError
    if any(one["class"] not in ("COLUMN_REF", "STAR") for one in chosen):
        raise LookupError
    if where:
        if any(one.get("class") in ("SUBQUERY", "WINDOW") for one in _every(where)):
            raise LookupError
        plan.where.append(where)
    if plan.names is not None:
        for part in (chosen, where):
            plan.names |= {
                one["column_names"][-1].lower() for one in _every(part) if one.get("class") == "COLUMN_REF"
            }
    if not top and any(one["alias"] for one in chosen):
        # Outside, the same name would be another column.
        raise LookupError
    plan.limit, node["modifiers"] = limit, []
    return plan


def _limit(modifiers: list[dict]) -> int | None:
    if not modifiers:
        return None
    [one] = modifiers if len(modifiers) == 1 else [{}]
    if one.get("type") != "LIMIT_MODIFIER" or one.get("limit_type") != "ROW_COUNT" or one["offset"]:
        raise LookupError
    if one["limit"]["type"] != "VALUE_CONSTANT" or one["limit"]["literal"]["kind"] != "INTEGER":
        raise LookupError
    return int(one["limit"]["literal"]["text"])


def _every(node) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
    for part in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from _every(part)


# What Odoo can look for itself. A domain is a list, where several conditions must all be true.


def _all_of(parts) -> list | None:
    return [one for part in parts if part for one in part] or None


def _any_of(parts: list[list | None]) -> list | None:
    """None stands for all rows."""
    if not all(parts):
        return None
    joined = [["&"] * (_count(part) - 1) + part for part in parts]
    return ["|"] * (len(parts) - 1) + [one for part in joined for one in part]


def _count(domain: list) -> int:
    """How many conditions stand next to each other in it."""
    return sum(isinstance(one, list) for one in domain) - sum(isinstance(one, str) for one in domain)


def _domain(node: dict, columns: dict[str, _Column]) -> list | None:
    if node["type"] == "CONJUNCTION_AND":
        return _all_of(_domain(one, columns) for one in node["children"])
    if node["type"] == "CONJUNCTION_OR":
        return _any_of([_domain(one, columns) for one in node["children"]])
    if node["type"] == "OPERATOR_IS_NULL" and node["children"][0]["class"] == "COLUMN_REF":
        column = columns.get(node["children"][0]["column_names"][-1].lower())
        if column and column.pushed and column.type in CAN_BE_EMPTY:
            return [[column.source, "=", False]]
        return None
    return _all_of(
        _condition(condition, column)
        for found in _conditions(node)
        if found and (condition := found[1])
        if (column := columns.get(condition.column.lower())) and column.pushed
    )


def _condition(condition: Condition, column: _Column) -> list | None:
    name, kind, sign = column.source, column.type, condition.compare
    if sign == "IS NOT NULL":
        return [[name, "!=", False]] if kind in ("many2one", "date", "datetime") else None
    texts = [text for _, text in condition.values]
    kinds = {one for one, _ in condition.values}
    if kind in ("char", "text", "selection"):
        # Odoo sees no difference between an empty text and none.
        if kinds != {"text"} or sign not in ("=", "IN") or "" in texts:
            return None
        return [[name, "in", texts]]
    if kind in ("integer", "float", "monetary", "many2one") and kinds == {"number"}:
        whole = kind in ("integer", "many2one")
        if whole and not all(re.fullmatch(r"-?\d{1,9}", text) for text in texts):
            return None
        values = [int(text) if whole else float(text) for text in texts]
        value = values if sign == "IN" else values[0]
        # To Odoo, a link to 0 is one that is empty.
        if kind == "many2one" and (sign not in ("=", "<>", "IN") or 0 in values):
            return None
        found = [[name, {"<>": "!=", "IN": "in"}.get(sign, sign), value]]
        if kind != "many2one" and name != "id" and COMPARE[sign](0, value):
            # An empty number arrives here as 0.
            return ["|", *found, [name, "=", False]]
        return found
    if kind == "date" and kinds == {"text"} and sign not in ("IN", "<>") and DAY.fullmatch(texts[0]):
        return [[name, sign, texts[0]]]
    if kind == "datetime" and kinds == {"text"} and sign not in ("IN", "<>") and MOMENT.fullmatch(texts[0]):
        # Odoo keeps parts of seconds, but doesn't show them.
        moment = datetime.fromisoformat(texts[0]).replace(microsecond=0)
        first = [name, ">=", str(moment)]
        last = [name, "<=", str(moment + timedelta(seconds=1))]
        return {">": [first], ">=": [first], "<": [last], "<=": [last], "=": [first, last]}[sign]
    return None
