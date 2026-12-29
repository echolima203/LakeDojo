"""Works out what a user's SQL would read and change, before any of it runs.

DuckDB itself parses the SQL, so we check exactly what it will run. It can only show
us the parts of a SELECT, so for a change we read the start ("INSERT INTO sales.orders")
ourselves and check the rest as a SELECT. Anything we don't recognise is refused.
"""

import json
import re
import threading
from dataclasses import dataclass, field

import duckdb

from .lake import LakeError, quote
from .outside import OutsideTable, find, is_outside, own_path

TABLE_SOURCES = {
    "BASE_TABLE",
    "EMPTY",
    "EXPRESSION_LIST",
    "JOIN",
    "PIVOT",
    "SHOW_REF",
    "SUBQUERY",
    "TABLE_FUNCTION",
}
REMOTE_FUNCTIONS = ("remote_query", "remote_files", "remote_api")
"""They do the same, for a query on a database, a path in a storage and a path of a web API."""
TABLE_FUNCTIONS = {"range", "generate_series", "unnest", "json_each", "json_tree"}
# Functions that show or change the server rather than the data.
SERVER_FUNCTIONS = re.compile(
    r"pg_(?!typeof$)|duckdb_|__internal_|current_(setting|query|schemas?|database|catalog|connection|transaction)"
    r"|currval|nextval|setval|getvariable|getenv|write_log|sleep_ms|parse_duckdb_log|txid_"
    r"|json_(de)?serialize_|json_execute|has_\w+_privilege|in_search_path|\w+_description$"
    r"|lakedojo_|query(_table)?$|get_block_size$|format_type$"
)
SYSTEM_VIEWS = re.compile(r"duckdb_|pg_|sqlite_|pragma_|information_schema")

NAME = r'("[^"]+"|[A-Za-z_]\w*)'
TARGET = rf"(?:lake\s*\.\s*)?{NAME}\s*\.\s*{NAME}"
COLUMNS = r'\s*(?P<columns>\((?:"[^"]*"|\w+|,|\s)*\))?'
CHANGES = {
    "create": rf"CREATE\s+TABLE\s+{TARGET}\s+AS\b(?P<rest>.*)",
    "replace": rf"CREATE\s+OR\s+REPLACE\s+TABLE\s+{TARGET}\s+AS\b(?P<rest>.*)",
    "insert": rf"INSERT\s+INTO\s+{TARGET}{COLUMNS}(?P<rest>.*)",
    "update": rf"UPDATE\s+{TARGET}\s+SET\b(?P<rest>.*)",
    "delete": rf"DELETE\s+FROM\s+{TARGET}(?P<rest>(?:\s+WHERE\b.*)?\s*;?\s*)",
    "drop": rf"DROP\s+TABLE\s+{TARGET}\s*;?\s*",
    "create_view": rf"CREATE\s+VIEW\s+{TARGET}{COLUMNS}\s*\bAS\b(?P<rest>.*)",
    "replace_view": rf"CREATE\s+OR\s+REPLACE\s+VIEW\s+{TARGET}{COLUMNS}\s*\bAS\b(?P<rest>.*)",
    "drop_view": rf"DROP\s+VIEW\s+{TARGET}\s*;?\s*",
}
VIEW_KINDS = ("create_view", "replace_view", "drop_view")
_NO_VIEW = (
    "A view can't use ai_query, because everyone who opens the view would pay for the same answers again. "
    "Save the answers in a table: CREATE TABLE schema.table AS SELECT ..."
)
_NO_CHANGE = (
    "UPDATE and DELETE can't use ai_query. Save the answers in a table first: "
    "CREATE TABLE schema.table AS SELECT ..."
)
ASKS_NOT = {
    "create_view": _NO_VIEW, "replace_view": _NO_VIEW, "update": _NO_CHANGE, "delete": _NO_CHANGE
}  # fmt: skip
PLAIN_TEXT = r"'(?:[^']|'')*'"
COPY = re.compile(
    rf"COPY\s+INTO\s+{TARGET}\s+FROM\s+(?P<rest>remote_(?:query|api)\s*\(\s*{PLAIN_TEXT}\s*,\s*{PLAIN_TEXT}\s*\))"
    rf"\s+NEW\s+ROWS\s+BY\s+(?P<by>{NAME})\s+KEY\s+(?P<key>{NAME}|\(\s*{NAME}(?:\s*,\s*{NAME})*\s*\))\s*;?\s*",
    re.IGNORECASE,
)
COPY_HELP = """COPY INTO needs a table, a query on a database, the column that shows what is new and the key:
COPY INTO sales.orders
FROM remote_query('crm', 'SELECT * FROM orders')
NEW ROWS BY updated_at
KEY id"""
CHANGES = {kind: re.compile(pattern, re.IGNORECASE | re.DOTALL) for kind, pattern in CHANGES.items()}
COMMENTS = re.compile(r"(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)

# Nobody writes a year or an id as 1,950. The same rule is in chart-data.ts.
PLAIN = re.compile(r"(^|[^a-z])(year|yr|jahr|année|annee|año|anno|id|code|zip)$|[a-z](Year|Id|ID)$")
# Functions that give back one of the values they get.
SAME_VALUE = {
    "any_value", "arg_max", "arg_min", "coalesce", "first", "last", "max", "max_by", "min", "min_by", "mode"
}  # fmt: skip

HELP = (
    "LakeDojo can run SELECT, CREATE TABLE ... AS SELECT, CREATE OR REPLACE TABLE ... AS SELECT, "
    "INSERT, UPDATE, DELETE, DROP TABLE, COPY INTO, CREATE VIEW ... AS SELECT, CREATE OR REPLACE VIEW and "
    "DROP VIEW. In a change, write the table or view as schema.table."
)


@dataclass
class View:
    """A view that a statement reads. It stands for a SELECT, which runs with its maker's rights."""

    path: str
    place: str
    """The temporary view or table that stands for it."""
    statement: "Statement"
    names: list[str]
    """Of its columns, when CREATE VIEW gave them."""
    columns: list[dict]
    """As they were when it was made. "kind" is the type for the engine."""
    maker: str
    remotes: dict = field(default_factory=dict)
    closed: bool = False
    """Whether the person who asks can't read what is behind it. Then nothing of that may show."""


@dataclass
class Statement:
    kind: str
    sql: str
    text: str = ""
    """As it was written."""
    reads: set[tuple[str, str]] = field(default_factory=set)
    """The (schema, table) pairs it reads."""
    params: set[str] = field(default_factory=set)
    """The names behind the $ in it, which need a value."""
    remote: set[tuple[str, str]] = field(default_factory=set)
    """The (connection, query) pairs it reads from other databases, with remote_query."""
    outside: list[OutsideTable] = field(default_factory=list)
    """The tables of other databases that it reads as connection.schema.table."""
    aliases: dict[str, set[str]] = field(default_factory=dict)
    """For each name given with AS, the columns behind it. An empty name is something else."""
    target: tuple[str, str] | None = None
    """The (schema, table) it changes. For "replace", the sql is only the SELECT."""
    rest: str = ""
    """What comes after the table in a change, such as the SELECT or the WHERE."""
    columns: list[str] = field(default_factory=list)
    """The columns that an INSERT or a CREATE VIEW names."""
    new_by: str = ""
    """For "copy", the column that shows which rows are new or changed."""
    key: list[str] = field(default_factory=list)
    """For "copy", the columns that tell the rows apart."""
    asks: bool = False
    """Whether it asks an AI model something, with ai_query."""
    rows: str = ""
    """For a change that writes what a SELECT gives: that SELECT, as it runs."""
    views: list[View] = field(default_factory=list)
    """The views it reads, each after those that it needs. See views.py."""


def is_plain(name: str, aliases: dict[str, set[str]] | None = None) -> bool:
    """Whether a whole number with this name is a year or an id, not an amount."""
    aliases, seen, waiting = aliases or {}, set(), [name]
    while waiting:
        name = waiting.pop().rstrip(' )"')
        if PLAIN.search(name) or PLAIN.search(name.lower()):
            continue
        behind = aliases.get(name.lower())
        if not behind or name.lower() in seen:
            return False
        seen.add(name.lower())
        waiting += behind
    return True


_parser = duckdb.connect(
    config={"autoload_known_extensions": "false", "autoinstall_known_extensions": "false"}
)
_parser_lock = threading.Lock()


Places = dict[tuple[str, str], str]
"""For each (schema, view), what stands for it."""


def understand(sql: str, views: Places | None = None, start: str = "") -> Statement:
    """With `views`, its sql reads what stands for them. `start` goes before the names of its places."""
    try:
        statement = _understand(sql, views or {})
    except RecursionError:
        raise LakeError("This query is nested too deeply.") from None
    statement.text = sql
    if start:
        for table in statement.outside:
            statement.sql = statement.sql.replace(
                f'temp.main."{table.place}"', f'temp.main."{start}{table.place}"'
            )
            table.place = start + table.place
    return statement


def _understand(sql: str, views: Places) -> Statement:
    body = sql[COMMENTS.match(sql).end() :]
    if not body.strip(" \n\t;"):
        raise LakeError("There is nothing to run.")
    for kind, pattern in CHANGES.items():
        if found := pattern.fullmatch(body):
            return _change(kind, found, views)
    if re.match(r"COPY\s+INTO\b", body, re.IGNORECASE):
        return _copy(body)
    statement = Statement("select", sql)
    statement.sql = _check_select(sql, statement, views)
    return statement


def _change(kind: str, found: re.Match, views: Places) -> Statement:
    schema, table = (part.strip('"').lower() for part in found.group(1, 2))
    target = f"lake.{quote(schema)}.{quote(table)}"
    parts = found.groupdict()
    rest, columns = parts.get("rest") or "", parts.get("columns") or ""
    if kind == "drop":
        return Statement(kind, f"DROP TABLE {target}", target=(schema, table))
    if kind == "drop_view":
        return Statement(kind, "", target=(schema, table))
    statement = Statement(kind, rest, target=(schema, table), rest=rest)
    statement.columns = [part.strip().strip('"') for part in columns.strip("()").split(",") if part.strip()]
    # The same text means the same thing after SELECT as it does in the change.
    before = {"update": "SELECT ", "delete": "SELECT 1 "}.get(kind, "")
    # `rest` stays as it was written, and `sql` is what runs.
    rest = _check_select(before + rest, statement, views)[len(before) :]
    if statement.asks and kind in ASKS_NOT:
        raise LakeError(ASKS_NOT[kind])
    for table in statement.outside:
        table.first_rows = False
    statement.rows = rest if kind in ("create", "replace", "insert") else ""
    if kind in ("replace", "create_view", "replace_view"):
        statement.sql = rest
        return statement
    start = {
        "create": f"CREATE TABLE {target} AS",
        "insert": f"INSERT INTO {target} {columns}",
        "update": f"UPDATE {target} SET",
        "delete": f"DELETE FROM {target}",
    }[kind]
    statement.sql = f"{start} {rest}"
    return statement


def _copy(body: str) -> Statement:
    """Only LakeDojo has this statement, so it never reaches DuckDB."""
    if not (found := COPY.fullmatch(body)):
        raise LakeError(COPY_HELP)
    schema, table = (part.strip('"').lower() for part in found.group(1, 2))
    statement = Statement("copy", body, target=(schema, table), rest=found["rest"])
    statement.new_by = found["by"].strip('"')
    statement.key = [name.strip('"') for name in re.findall(NAME, found["key"])]
    _check_select(f"SELECT * FROM {statement.rest}", statement)
    return statement


def _check_select(sql: str, statement: Statement, views: Places | None = None) -> str:
    """Gives back the SQL to run, where views and tables of other databases have a place here."""
    with _parser_lock:
        parsed = json.loads(_parser.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if parsed["error"]:
        if parsed["error_type"] == "not implemented":
            raise LakeError(HELP)
        message, position = parsed["error_message"], parsed.get("position")
        line = f"Line {sql.count(chr(10), 0, int(position)) + 1}: " if position else ""
        raise LakeError(f"{line}{message}")
    if len(parsed["statements"]) != 1:
        raise LakeError("Run one statement at a time. Select the one you want to run.")
    _walk(parsed["statements"][0], frozenset(), statement)
    statement.outside, sql = find(parsed["statements"][0], sql, views or {})
    return sql


def _walk(node, named: frozenset[str], statement: Statement) -> None:
    """`named` holds the WITH names that can be used at this point."""
    if isinstance(node, list):
        for part in node:
            _walk(part, named, statement)
        return
    if not isinstance(node, dict):
        return

    function = str(node.get("function_name", "")).lower()
    if SERVER_FUNCTIONS.match(function):
        raise LakeError(f"The function {function} is not available here.")

    if function == "ai_query":
        statement.asks = True

    if node.get("type") == "VALUE_PARAMETER":
        statement.params.add(str(node.get("identifier", "")))

    if "class" not in node and "alias" in node and "sample" in node:  # a source in FROM
        kind = node["type"]
        if kind not in TABLE_SOURCES or (kind == "SHOW_REF" and not node["query"]):
            raise LakeError(HELP)
        if kind == "TABLE_FUNCTION":
            name = str(node["function"].get("function_name", "")).lower()
            if name in REMOTE_FUNCTIONS:
                statement.remote.add(_remote_query(name, node["function"]))
            elif name not in TABLE_FUNCTIONS:
                raise LakeError(
                    f"{name or 'This function'} can't be used after FROM. Upload the data as a table first."
                )
        if kind == "BASE_TABLE":
            _read_table(node["qualified_name"]["path"], named, statement.reads)

    if node.get("class") and node.get("alias"):
        statement.aliases.setdefault(node["alias"].lower(), set()).add(_column_behind(node))

    if with_names := [entry["key"].lower() for entry in (node.get("cte_map") or {}).get("map", [])]:
        for name in with_names:
            if not re.fullmatch(r"\w[\w ]*", name) or SYSTEM_VIEWS.match(name):
                raise LakeError(f'"{name}" can\'t be used as a name in WITH. Choose another one.')
        named = named | set(with_names)
    for part in node.values():
        _walk(part, named, statement)


def _column_behind(node: dict) -> str:
    while True:
        function = str(node.get("function_name", "")).lower()
        given = [argument["expression"] for argument in node.get("arguments") or []]
        if node["class"] == "COLUMN_REF":
            return node["column_names"][-1]
        if node["class"] == "CAST":
            node = node["child"]
        elif function == "date_part" and given:
            # EXTRACT(year FROM day) arrives like this too.
            return str((given[0].get("literal") or {}).get("text", "")).lower()
        elif function == "year":
            return "year"
        elif function in SAME_VALUE and given:
            node = given[0]
        else:
            return ""


def _remote_query(name: str, function: dict) -> tuple[str, str]:
    given = [argument["expression"] for argument in function["arguments"] if not argument["name"]]
    texts = [
        value["literal"]["text"]
        for value in given
        if value["type"] == "VALUE_CONSTANT" and value["literal"]["kind"] == "STRING"
    ]
    if len(function["arguments"]) != 2 or len(texts) != 2:
        raise LakeError(
            "remote_files needs the name of a connection and a path, both as text: "
            "remote_files('archive', 'sales/*.csv')."
            if name == "remote_files"
            else "remote_query needs the name of a connection and a query, both as text: "
            "remote_query('crm', 'SELECT * FROM orders')."
        )
    return texts[0], texts[1]


def _read_table(path: list[str], named: frozenset[str], reads: set[tuple[str, str]]) -> None:
    if is_outside(path):
        return
    path = own_path(path)
    if len(path) == 1 and path[0] in named:
        return
    if len(path) != 2:
        raise LakeError(
            f'Can\'t find the table "{".".join(path)}". '
            "Write it as schema.table, as in sales.orders, "
            "or as connection.schema.table for another database."
        )
    reads.add((path[0], path[1]))
