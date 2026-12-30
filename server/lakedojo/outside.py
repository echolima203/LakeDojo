"""Tables of other databases in a query, written as connection.schema.table.

`find` runs before anything else: it finds these tables in the SQL and gives each a place to
stand, a temporary table that only this run has. `query_for` then writes the query that fills
it. That one asks for no more columns and rows than the SQL can use, as far as we can be sure.

The SQL itself still runs here with all of its conditions. So a condition that goes along may let
too many rows through, but never too few. Where another database could see it differently, such as
with < on texts, the condition stays here.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .lake import LakeError, quote

PART = r'(?:"(?:[^"]|"")+"|`[^`]+`|[^\W\d]\w*)'
SPACE = r"(?:\s|--[^\n]*\n|/\*.*?\*/)*"
PLACE = re.compile(rf"{PART}{SPACE}\.{SPACE}{PART}{SPACE}\.{SPACE}{PART}", re.DOTALL)
OWN_PLACE = re.compile(rf"{PART}(?:{SPACE}\.{SPACE}{PART}){{1,2}}", re.DOTALL)
ONE_NAME = re.compile(PART)
DESCRIBE = re.compile(rf"{SPACE}(?:DESCRIBE|DESC|SHOW|SUMMARIZE)\s{SPACE}(?:TABLE\s{SPACE})?", re.I | re.S)
OWN_DATABASES = {"system", "temp", "memory"}
"""What the engine itself has under these names is never for people."""

COMPARE = {
    "COMPARE_EQUAL": "=",
    "COMPARE_GREATERTHAN": ">",
    "COMPARE_GREATERTHANOREQUALTO": ">=",
    "COMPARE_LESSTHAN": "<",
    "COMPARE_LESSTHANOREQUALTO": "<=",
    "COMPARE_NOTEQUAL": "<>",
}
TURNED = {"=": "=", "<>": "<>", ">": "<", ">=": "<=", "<": ">", "<=": ">="}
MAX_LIST = 1000

NUMBER = re.compile(r"-?\d{1,18}(\.\d{1,18})?")
DAY = re.compile(r"(19|20)\d\d-\d\d-\d\d")
MOMENT = re.compile(rf"{DAY.pattern}([ T]\d\d:\d\d(:\d\d(\.\d{{1,6}})?)?)?")
# In each database, a text without these is the same between two quotes.
EASY_TEXT = re.compile(r"[^'\\\x00-\x1f]{0,1000}")

NUMBERS = {
    "bigint", "byte", "decimal", "double", "float8", "int", "int2", "int4", "int8", "long", "mediumint",
    "numeric", "short", "smallint", "tinyint", "year",
}  # fmt: skip
"""Not the floats of 4 bytes, which some databases round when they hand them over."""
TEXTS = {"bpchar", "char", "name", "nchar", "nvarchar", "string", "text", "varchar"}


@dataclass(frozen=True)
class Dialect:
    """How a database writes the little that we ask of it."""

    quote: Callable[[str], str]
    moments: dict[str, str]
    """For each type that holds a day or a time, how to write one, with {} where it goes."""
    text: str = "'{}'"
    zoned: frozenset[str] = frozenset()
    """The types whose times arrive here with a time zone."""
    top: bool = False
    """SELECT TOP 5 instead of LIMIT 5."""
    limit: str = "LIMIT {}"
    """How it goes at the end, in the other databases."""
    count: str = "COUNT(*)"
    no_texts: frozenset[str] = frozenset()
    """The types that it can't compare with a text."""
    same_texts: bool = False
    """Only the same texts are equal, so not A and a."""
    texts_in_order: bool = False
    """It sorts texts by their bytes, as DuckDB does. SAP keeps its days in texts, such as 20260131."""
    odd_days: bool = False
    """It can hold days that arrive here as nothing."""
    seconds_off: int = 0
    """How far a time can change on the way, because it is more precise there."""


@dataclass(frozen=True)
class Condition:
    column: str
    compare: str
    """One of the signs in COMPARE, IN or IS NOT NULL."""
    values: tuple[tuple[str, str], ...] = ()
    """Each with its kind: number or text."""


@dataclass
class OutsideTable:
    connection: str
    schema: str
    name: str
    place: str = ""
    """The temporary table that stands for it."""
    names: frozenset[str] | None = None
    """Every name of a column in the whole SQL, in lower case. None is for all columns."""
    conditions: list[Condition] = field(default_factory=list)
    all_conditions: bool = False
    """Whether nothing else decides which rows of it count."""
    limit: int | None = None
    first_rows: bool = False
    """Whether its rows are the result, so that no more are needed than a page shows."""

    @property
    def path(self) -> str:
        return f"{self.connection}.{self.schema}.{self.name}"


def is_outside(path: list[str]) -> bool:
    return len(path) == 3 and path[0].lower() != "lake"


def own_path(path: list[str]) -> list[str]:
    path = [part.lower() for part in path]
    return path[1:] if len(path) == 3 and path[0] == "lake" else path


def find(
    node: dict, sql: str, views: dict[tuple[str, str], str] | None = None
) -> tuple[list[OutsideTable], str]:
    """The tables of other databases in a parsed SELECT, and the SQL that reads their places. It also
    reads the places of these views."""
    changes = []
    for one in _all(node) if views else ():
        if _is_table(one) and (place := views.get(tuple(own_path(one["qualified_name"]["path"])))):
            path = ".".join(one["qualified_name"]["path"])
            if one.get("at_clause"):
                raise LakeError(f"{path} is a view, and only a table has older versions to look at.")
            shape = ONE_NAME if one.get("alone") else OWN_PLACE
            changes.append(_change(one, path, one["qualified_name"]["path"][-1], place, sql, shape))
    if not any(_is_table(one) and is_outside(one["qualified_name"]["path"]) for one in _all(node)):
        return [], _changed(sql, changes)
    names: set[str] = set()
    alone: set[str] = set()
    for one in _all(node):
        if one.get("class") == "COLUMN_REF":
            parts = [part.lower() for part in one["column_names"]]
            names |= set(parts)
            alone |= set(parts) if len(parts) == 1 else set()
        if one.get("type") == "JOIN":
            names |= {name.lower() for name in one["using_columns"]}
    everything = any(
        one.get("class") == "POSITIONAL_REFERENCE" or one.get("ref_type") == "NATURAL" for one in _all(node)
    )
    found = []
    for one, table in _tables(node, sql):
        called = (one["alias"] or table.name).lower()
        # SELECT o FROM ... AS o is the whole row.
        if table.names is not None and not (everything or called in alone):
            table.names = frozenset(names)
        else:
            table.names = None
        table.place = f"outside_{len(found)}"
        found.append(table)
        changes.append(_change(one, table.path, table.name, table.place, sql, PLACE))
    return found, _changed(sql, changes)


def _changed(sql: str, changes: list[tuple[int, int, str]]) -> str:
    text = sql.encode()
    for start, end, new in sorted(changes, reverse=True):
        text = text[:start] + new.encode() + text[end:]
    return text.decode()


def _all(node):
    if isinstance(node, list):
        for part in node:
            yield from _all(part)
    elif isinstance(node, dict):
        yield node
        for part in node.values():
            yield from _all(part)


def _is_table(node: dict) -> bool:
    return node.get("type") == "BASE_TABLE" and "qualified_name" in node


def _change(
    node: dict, path: str, name: str, place: str, sql: str, shape: re.Pattern
) -> tuple[int, int, str]:
    """From where to where the name of a table goes, and what comes instead."""
    text = sql.encode()
    start = node["query_location"]
    after = f" AS {quote(name)}" if not node["alias"] else ""
    if start >= len(text):  # In DESCRIBE crm.public.orders, DuckDB doesn't say where it is.
        if not (before := DESCRIBE.match(sql)) or not shape.match(sql, before.end()):
            raise LakeError(f"Put a SELECT around {path}: (SELECT * FROM {path}).")
        start, after = len(sql[: before.end()].encode()), ""
    if not (written := shape.match(text[start:].decode())):
        other = " Use remote_query for it." if shape is PLACE else ""
        raise LakeError(f"LakeDojo can't read {path} in this place.{other}")
    return start, start + len(written[0].encode()), f"temp.main.{quote(place)}{after}"


def _tables(node, sql: str, about: dict[int, OutsideTable] | None = None, top: bool = True):
    """Each table of another database with its node. `about` has what the SELECT around it says."""
    about = {} if about is None else about
    if isinstance(node, list):
        for part in node:
            yield from _tables(part, sql, about, False)
        return
    if not isinstance(node, dict):
        return
    if node.get("type") == "SELECT_NODE":
        _look_at_select(node, about, top)
    if node.get("type") == "SHOW_REF" and node.get("query") and node.get("show_type") == "DESCRIBE":
        for one in _all(node["query"]):
            if _is_table(one):
                about[id(one)] = OutsideTable("", "", "", limit=1)
    if _is_table(node) and is_outside(path := node["qualified_name"]["path"]):
        if path[0].lower() in OWN_DATABASES:
            raise LakeError(f'Can\'t find the table "{".".join(path)}".')
        if node.get("at_clause"):
            raise LakeError("Only a table in LakeDojo has older versions to look at.")
        table = about.get(id(node)) or OutsideTable("", "", "")
        table.connection, table.schema, table.name = path[0].lower(), path[1], path[2]
        yield node, table
    # The first SELECT_NODE inside the statement is the one that gives the result.
    for part in node.values():
        yield from _tables(part, sql, about, top and node.get("type") != "SELECT_NODE" and "node" in node)


def _look_at_select(node: dict, about: dict[int, OutsideTable], top: bool) -> None:
    """What this SELECT needs of the tables in its own FROM."""
    sources: list[dict] = []
    plain = _sources(node["from_table"], sources)
    inside = {key: part for key, part in node.items() if key not in ("from_table", "cte_map")}
    stars = [one.get("relation_name", "").lower() for one in _all(inside) if one.get("class") == "STAR"]
    sampled = bool(node.get("sample")) or any(source.get("sample") for source in sources)
    where = _conditions(node["where_clause"]) if plain and not sampled else [None]
    for source in sources:
        if not _is_table(source) or not is_outside(source["qualified_name"]["path"]):
            continue
        name = (source["alias"] or source["qualified_name"]["path"][-1]).lower()
        renamed = bool(source["column_name_alias"])
        table = about.get(id(source)) or OutsideTable("", "", "")
        table.names = None if renamed or "" in stars or name in stars else frozenset()
        if not renamed:
            table.conditions = [
                condition
                for found in where
                if found
                for owner, condition in [found]
                if owner == name or (not owner and len(sources) == 1)
            ]
        table.all_conditions = len(table.conditions) == len(where) and not renamed
        about[id(source)] = table
        if plain and not sampled and len(sources) == 1 and table.limit is None:
            _look_at_limit(node, table, top)


def _sources(source: dict, found: list[dict]) -> bool:
    """Collects what is joined here. False when a join needs more than the rows that match."""
    if source["type"] != "JOIN":
        found.append(source)
        return True
    plain = (
        source["ref_type"] in ("REGULAR", "NATURAL", "CROSS")
        and source["join_type"] in ("INNER", "LEFT", "RIGHT", "OUTER", "FULL", "SEMI", "ANTI")
        and not source.get("ranking_expression")
    )
    left = _sources(source["left"], found)
    return _sources(source["right"], found) and left and plain


def _look_at_limit(node: dict, table: OutsideTable, top: bool) -> None:
    """Sets the limit when each row of the table is a row of the result."""
    grouped = node["group_expressions"] or node["group_sets"] or node["having"] or node["qualify"]
    if grouped or node["aggregate_handling"] != "STANDARD_HANDLING":
        return
    for one in _all(node["select_list"]):
        kind = one.get("class")
        if kind in ("WINDOW", "SUBQUERY") or (kind == "FUNCTION" and not one.get("is_operator")):
            return  # It can be a sum, or give several rows.
    limits = node["modifiers"]
    if any(one["type"] != "LIMIT_MODIFIER" for one in limits) or len(limits) > 1:
        return
    limit, skip = None, 0
    if limits:
        if limits[0].get("limit_type") != "ROW_COUNT":
            return
        limit, skip = (_whole(limits[0][part]) for part in ("limit", "offset"))
        if (limits[0]["limit"] and limit is None) or (limits[0]["offset"] and skip is None):
            return
    if limit is not None:
        table.limit = limit + (skip or 0)
    table.first_rows = top and not skip


def _whole(node: dict | None) -> int | None:
    if node and node.get("type") == "VALUE_CONSTANT" and node["literal"]["kind"] == "INTEGER":
        text = node["literal"]["text"]
        return int(text) if text.isdigit() and len(text) < 10 else None
    return None


def _conditions(node: dict | None) -> list[tuple[str, Condition] | None]:
    """The parts between AND, each with the name before the column. None is for what stays here."""
    if not node:
        return []
    kind = node["type"]
    if kind == "CONJUNCTION_AND":
        return [one for part in node["children"] for one in _conditions(part)]
    if kind == "COMPARE_BETWEEN":
        ends = (("COMPARE_GREATERTHANOREQUALTO", "lower"), ("COMPARE_LESSTHANOREQUALTO", "upper"))
        return [_comparison(sign, node["input"], node[end]) for sign, end in ends]
    if kind in COMPARE:
        return [_comparison(kind, node["left"], node["right"])]
    if kind == "OPERATOR_IS_NOT_NULL" and (column := _column(node["children"][0])):
        return [(column[0], Condition(column[1], "IS NOT NULL"))]
    if kind == "COMPARE_IN" and (column := _column(node["children"][0])):
        values = [_value(one) for one in node["children"][1:]]
        if all(values) and len(values) <= MAX_LIST:
            return [(column[0], Condition(column[1], "IN", tuple(values)))]
    return [None]


def _comparison(kind: str, left: dict, right: dict) -> tuple[str, Condition] | None:
    sign = COMPARE[kind]
    if _value(left):
        left, right, sign = right, left, TURNED[sign]
    column, value = _column(left), _value(right)
    return (column[0], Condition(column[1], sign, (value,))) if column and value else None


def _column(node: dict) -> tuple[str, str] | None:
    if node["class"] != "COLUMN_REF" or len(node["column_names"]) > 2:
        return None
    *owner, name = node["column_names"]
    return (owner[0].lower() if owner else ""), name


def _value(node: dict) -> tuple[str, str] | None:
    if node["type"] == "OPERATOR_CAST" and not node["try_cast"]:
        if node["type_expr"].get("type_name", "").upper() in ("DATE", "TIMESTAMP"):
            inside = _value(node["child"])
            whole = node["type_expr"]["type_name"].upper() == "TIMESTAMP" or (
                inside and DAY.fullmatch(inside[1])
            )
            return inside if inside and inside[0] == "text" and whole else None
        return None
    if node["type"] != "VALUE_CONSTANT":
        return None
    literal = node["literal"]
    if literal["kind"] in ("INTEGER", "NUMERIC") and NUMBER.fullmatch(literal["text"]):
        return "number", literal["text"]
    return ("text", literal["text"]) if literal["kind"] == "STRING" else None


# The query for the other database


def query_for(
    table: OutsideTable, place: str, columns: list[dict], dialect: Dialect, shown: int, utc: bool
) -> tuple[str, bool]:
    """The query that fills the place of a table, and whether it only counts the rows.

    `columns` are those of the table, `shown` is how many rows a page shows, and `utc` says
    whether times are in UTC here.
    """
    wanted = [one for one in columns if table.names is None or one["name"].lower() in table.names]
    kinds: dict[str, dict | None] = {}
    for one in columns:
        # With two columns that differ only in A and a, we can't tell which one is meant.
        kinds[one["name"].lower()] = None if one["name"].lower() in kinds else one
    where, exact = [], table.all_conditions
    for condition in table.conditions:
        column = kinds.get(condition.column.lower())
        written = _write(condition, column, dialect, utc) if column else None
        if written:
            where.append(written[0])
        exact = exact and bool(written) and written[1]
    limits = [table.limit, shown if table.first_rows else None]
    limit = min((one for one in limits if one is not None), default=None) if exact else None
    if not wanted and limit is None:
        return f"SELECT {dialect.count} AS n FROM {place}", True
    list_of = ", ".join(dialect.quote(one["name"]) for one in wanted or columns[:1])
    if table.names is None:
        list_of = "*"
    top = f"TOP {limit} " if dialect.top and limit is not None else ""
    query = f"SELECT {top}{list_of} FROM {place}"
    if where:
        query += " WHERE " + " AND ".join(where)
    if limit is not None and not dialect.top:
        query += " " + dialect.limit.format(limit)
    return query, False


def _write(condition: Condition, column: dict, dialect: Dialect, utc: bool) -> tuple[str, bool] | None:
    """The condition for the other database, and whether it lets exactly the right rows through."""
    name, kind, sign = dialect.quote(column["name"]), column["type"], condition.compare
    is_time = kind in dialect.moments
    if sign == "IS NOT NULL":
        return f"{name} IS NOT NULL", kind in NUMBERS or (is_time and not dialect.odd_days)
    kinds = {kind for kind, _ in condition.values}
    texts = [text for _, text in condition.values]
    if kind in NUMBERS and kinds == {"number"}:
        written, exact = texts, True
    elif kind in TEXTS - dialect.no_texts and kinds == {"text"} and sign != "<>":
        ordered = sign not in ("=", "IN")
        if ordered and not (dialect.texts_in_order and texts[0].isascii()):
            return None
        if not all(EASY_TEXT.fullmatch(text) for text in texts):
            return None
        written = [dialect.text.format(text) for text in texts]
        exact = dialect.same_texts and kind not in ("bpchar", "char", "nchar")
    elif is_time and kinds == {"text"} and sign not in ("IN", "<>"):
        return _write_moment(name, kind, sign, texts[0], dialect, utc)
    else:
        return None
    if sign == "IN":
        return f"{name} IN ({', '.join(written)})", exact
    return f"{name} {sign} {written[0]}", exact


def _write_moment(
    name: str, kind: str, sign: str, text: str, dialect: Dialect, utc: bool
) -> tuple[str, bool] | None:
    form = dialect.moments[kind]
    if not (DAY if kind == "date" else MOMENT).fullmatch(text):
        return None
    try:
        moment = datetime.fromisoformat(text)
        if kind == "date":
            off = timedelta(0)
        elif kind in dialect.zoned and not utc:
            off = timedelta(days=1)
        else:
            off = timedelta(seconds=dialect.seconds_off)

        def write(moment: datetime) -> str:
            shape = "%Y-%m-%d" if kind == "date" else "%Y-%m-%d %H:%M:%S.%f"
            return form.format(moment.strftime(shape))

        exact = not off and not dialect.odd_days
        if sign == "=" and off:
            return f"{name} BETWEEN {write(moment - off)} AND {write(moment + off)}", False
        moved = {">": -off, ">=": -off, "<": off, "<=": off}.get(sign, timedelta(0))
        return f"{name} {sign} {write(moment + moved)}", exact
    except (ValueError, OverflowError):
        return None
