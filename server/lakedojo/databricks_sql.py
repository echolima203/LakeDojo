"""SQL as people write it in Databricks.

DuckDB runs all SQL here, and it knows most of what Databricks knows. Where it doesn't, such as with
date_format or VERSION AS OF, `translate` writes the same query for DuckDB. Only a query that DuckDB
can't understand gets that far, so nothing changes for the others. A function that both have keeps the
meaning that it has in DuckDB, or the same text would mean two things.

What comes out is checked like any other SQL. Nothing in here decides what a person may do.
"""

import threading

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.dialects.databricks import Databricks
from sqlglot.dialects.duckdb import DuckDB

UNITS = {"second", "minute", "hour", "day", "week", "month", "quarter", "year", "millisecond", "microsecond"}
MONTHS = {"mon": "month", "mm": "month", "yy": "year", "yyyy": "year"}

_known: dict[str, list[tuple[int, float]]] = {}
_lock = threading.Lock()


def _functions() -> dict[str, list[tuple[int, float]]]:
    """How many values each function of DuckDB takes: at least and at most."""
    with _lock:
        if not _known:
            with duckdb.connect() as con:
                rows = con.execute(
                    "SELECT DISTINCT lower(function_name), len(parameters), varargs IS NOT NULL, "
                    "function_type LIKE '%macro' FROM duckdb_functions()"
                )
                for name, takes, more, macro in rows.fetchall():
                    # The list doesn't say which values a macro can do without.
                    least = 0 if macro else takes
                    _known.setdefault(name, []).append((least, float("inf") if more else takes))
        return _known


def in_duckdb(name: str, values: int) -> bool:
    return any(least <= values <= most for least, most in _functions().get(name.lower(), ()))


def is_foreign(name: str, values: list[dict]) -> bool:
    """Whether DuckDB can't have meant this function, and Databricks can. `values` as DuckDB parsed them."""
    name = name.lower()
    if differs := DIFFERS.get(name):
        return differs(values)
    return not in_duckdb(name, len(values)) and name.upper() in _Reader.Parser.FUNCTIONS


def _constant(node: dict) -> str | None:
    """INTEGER or STRING, when it is written out."""
    while (
        node.get("class") == "FUNCTION" and node.get("function_name") == "-" and len(node["arguments"]) == 1
    ):
        node = node["arguments"][0]["expression"]
    return (node.get("literal") or {}).get("kind")


def _is_column(node: dict, names: set[str] | None = None) -> bool:
    return node.get("class") == "COLUMN_REF" and (names is None or node["column_names"][-1].lower() in names)


def _some_days(values: list[dict]) -> bool:
    return len(values) == 2 and (_constant(values[1]) == "INTEGER" or _is_column(values[1]))


def _loose_unit(values: list[dict]) -> bool:
    return len(values) == 2 or (len(values) == 3 and _is_column(values[0], UNITS))


# DuckDB has these too, and takes other values.
DIFFERS = {
    "aggregate": lambda values: any(value.get("class") == "LAMBDA" for value in values),
    "date_add": _some_days,
    "date_diff": _loose_unit,
    "date_sub": _some_days,
    "date_trunc": lambda values: (
        bool(values) and str((values[0].get("literal") or {}).get("text", "")).lower() in MONTHS
    ),
    "datediff": _loose_unit,
    "element_at": lambda values: len(values) == 2 and _constant(values[1]) == "INTEGER",
    "map": lambda values: bool(values) and _constant(values[0]) is not None,
    "to_timestamp": lambda values: (
        len(values) == 2 or (len(values) == 1 and _constant(values[0]) == "STRING")
    ),
    "trunc": lambda values: len(values) == 2 and _constant(values[1]) == "STRING",
}


def _own(name: str, build):
    """Leaves a function alone when DuckDB has it."""

    def read(args, *more):
        if name not in OURS and name.lower() not in DIFFERS and in_duckdb(name, len(args)):
            return exp.Anonymous(this=name.lower(), expressions=args)
        return build(args, *more)

    # The parser looks at how many values the builder takes.
    if "dialect" in getattr(getattr(build, "__code__", None), "co_varnames", ()):
        return lambda args, dialect: read(args, dialect)
    return lambda args: read(args)


def _call(name: str, *values) -> exp.Anonymous:
    return exp.Anonymous(this=name, expressions=list(values))


def _cast(value: exp.Expression, kind: str) -> exp.Expression:
    return exp.cast(value, kind, dialect="duckdb")


def _unix_time(args: list) -> exp.Expression:
    if not args:
        moment = _call("now")
    elif len(args) == 2:
        moment = exp.StrToTime(this=args[0], format=_format(args[1]))
    else:
        moment = _cast(args[0], "TIMESTAMP")
    return _cast(_call("epoch", moment), "BIGINT")


def _from_unix_time(args: list) -> exp.Expression:
    moment = _call("make_timestamp", _cast(args[0], "BIGINT") * exp.Literal.number(1000000))
    shape = _format(args[1]) if len(args) > 1 else exp.Literal.string("%Y-%m-%d %H:%M:%S")
    return _call("strftime", moment, shape)


def _format(node: exp.Expression) -> exp.Expression:
    """yyyy-MM-dd becomes %Y-%m-%d."""
    if not (isinstance(node, exp.Literal) and node.is_string):
        raise sqlglot.errors.UnsupportedError("the format has to be a text")
    return Databricks.format_time(node) or node


def _is_text(node: exp.Expression) -> bool:
    return isinstance(node, exp.Literal) and node.is_string


def _unit(node: exp.Expression) -> exp.Expression:
    name = node.name.lower()
    return exp.Literal.string(MONTHS.get(name, name)) if _is_text(node) or name in UNITS else node


def _days_between(args: list) -> exp.Expression:
    if len(args) == 2:
        end, start = args
        return _call("date_diff", exp.Literal.string("day"), _cast(start, "DATE"), _cast(end, "DATE"))
    unit, start, end = args
    return _call("date_diff", _unit(unit), _cast(start, "TIMESTAMP"), _cast(end, "TIMESTAMP"))


def _add_days(sign: int):
    def build(args: list) -> exp.Expression:
        day, days = args
        if isinstance(days, exp.Interval):
            return _call("date_add" if sign > 0 else "date_sub", day, days)
        return _cast(_cast(day, "DATE") + _call("to_days", days * exp.Literal.number(sign)), "DATE")

    return build


def _truncate(args: list) -> exp.Expression:
    if len(args) != 2 or not _is_text(args[1]):
        return _call("trunc", *args)
    return _cast(_call("date_trunc", _unit(args[1]), _cast(args[0], "DATE")), "DATE")


def _element_at(args: list) -> exp.Expression:
    values, place = args
    if (place.this if isinstance(place, exp.Neg) else place).is_int:
        return _call("list_extract", values, place)
    return _call("element_at", values, place)


def _map(args: list) -> exp.Expression:
    if not args or isinstance(args[0], exp.Array):
        return _call("map", *args)
    keys, values = exp.Array(expressions=args[::2]), exp.Array(expressions=args[1::2])
    return _call("map", keys, values)


def _to_timestamp(args: list) -> exp.Expression:
    if len(args) == 2:
        return exp.StrToTime(this=args[0], format=_format(args[1]))
    return _cast(args[0], "TIMESTAMP") if _is_text(args[0]) else _call("to_timestamp", *args)


def _substring_index(args: list) -> exp.Expression:
    text, sign, count = args
    parts = _call("string_split", text, sign)
    negative = isinstance(count, exp.Neg)
    number = count.this if negative else count
    if not (isinstance(number, exp.Literal) and number.is_int):
        raise sqlglot.errors.UnsupportedError("substring_index needs a number")
    chosen = (
        _call("list_slice", parts, exp.Neg(this=number.copy()), exp.Literal.number(-1))
        if negative
        else _call("list_slice", parts, exp.Literal.number(1), number.copy())
    )
    return _call("array_to_string", chosen, sign.copy())


def _with_commas(args: list) -> exp.Expression:
    number, places = args
    if not (isinstance(places, exp.Literal) and places.is_int):
        raise sqlglot.errors.UnsupportedError("format_number needs a number")
    return _call("format", exp.Literal.string(f"{{:,.{places.name}f}}"), _cast(number, "DOUBLE"))


OURS = {
    "AGGREGATE": lambda args: _call("list_reduce", args[0], args[2], args[1]),
    "DATE_ADD": _add_days(1),
    "DATE_DIFF": _days_between,
    "DATE_SUB": _add_days(-1),
    "DATE_TRUNC": lambda args: _call("date_trunc", _unit(args[0]), *args[1:]),
    "DATEDIFF": _days_between,
    "ELEMENT_AT": _element_at,
    "FORMAT_NUMBER": _with_commas,
    "FROM_UNIXTIME": _from_unix_time,
    "ISNOTNULL": lambda args: exp.Paren(this=exp.Not(this=exp.Is(this=args[0], expression=exp.Null()))),
    "ISNULL": lambda args: exp.Paren(this=exp.Is(this=args[0], expression=exp.Null())),
    "MAP": _map,
    "NOW": lambda args: _call("now"),
    "REDUCE": lambda args: _call("list_reduce", args[0], args[2], args[1]),
    "STD": lambda args: _call("stddev", *args),
    "SUBSTRING_INDEX": _substring_index,
    "TO_TIMESTAMP": _to_timestamp,
    "TRUNC": _truncate,
    "UNIX_TIMESTAMP": _unix_time,
}
# These make other functions than Databricks means, and DuckDB has nothing like them.
WITHOUT = {"FROM_JSON", "PARSE_JSON", "POSEXPLODE", "POSEXPLODE_OUTER", "SCHEMA_OF_JSON", "STACK", "ZIP_WITH"}


class _Reader(Databricks):
    # As DuckDB has it, or a query would change when one word in it does.
    INDEX_OFFSET = 1
    NULL_ORDERING = "nulls_are_last"

    class Parser(Databricks.Parser):
        FUNCTIONS = {
            name: _own(name, build)
            for name, build in {**Databricks.Parser.FUNCTIONS, **OURS}.items()
            if name not in WITHOUT
        }


class _Writer(DuckDB):
    class Generator(DuckDB.Generator):
        TRANSFORMS = {
            **DuckDB.Generator.TRANSFORMS,
            exp.Version: lambda self, node: (
                f"AT ({'TIMESTAMP' if node.name.upper() == 'TIMESTAMP' else 'VERSION'} => "
                f"{self.sql(node, 'expression')})"
            ),
        }


def translate(sql: str) -> str | None:
    """The same query for DuckDB. None when this isn't SQL of Databricks either."""
    try:
        found = sqlglot.parse(sql, read=_Reader)
        if len(found) != 1 or not isinstance(found[0], exp.Query | exp.Values):
            return None
        return found[0].sql(
            dialect=_Writer,
            comments=False,
            unsupported_level=sqlglot.ErrorLevel.RAISE,
            normalize_functions=False,
        )
    except (sqlglot.errors.SqlglotError, ValueError, RecursionError, TypeError, IndexError, AttributeError):
        return None


def split(sql: str) -> list[str]:
    """The statements in a text with ; between them. Without the empty ones."""
    text, found, start, empty = sql.encode(), [], 0, True
    tokens = duckdb.tokenize(sql)
    for place, kind in tokens:
        if kind == duckdb.token_type.operator and text[place : place + 1] == b";":
            if not empty:
                found.append(text[start:place].decode())
            start, empty = place + 1, True
        elif kind != duckdb.token_type.comment:
            empty = False
    if not empty:
        found.append(text[start:].decode())
    return found if len(found) > 1 else [sql]
