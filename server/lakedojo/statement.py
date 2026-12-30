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

from .databricks_sql import is_foreign, split, translate
from .lake import LakeError, quote
from .outside import OutsideTable, find, is_outside, own_path
from .table_sql import TEXT, Merge, plain, read_alter, read_columns, read_merge, read_show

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

NAME = r'("[^"]+"|`[^`]+`|[A-Za-z_]\w*)'
# The schema can only be left out after USE.
TARGET = rf"(?:lake\s*\.\s*)?(?:{NAME}\s*\.\s*)?{NAME}"
COLUMNS = r'\s*(?P<columns>\((?:"[^"]*"|`[^`]*`|\w+|,|\s)*\))?'
THERE = r"(?P<unless>IF\s+NOT\s+EXISTS\s+)?"
GONE = r"(?P<unless>IF\s+EXISTS\s+)?"
END = r"\s*;?\s*"
USING = r"(?:\s+USING\s+(?:DELTA|ICEBERG|PARQUET)\b)?"
CHANGES = {
    "create": rf"CREATE\s+TABLE\s+{THERE}{TARGET}{USING}\s+AS\b(?P<rest>.*)",
    "replace": rf"CREATE\s+OR\s+REPLACE\s+TABLE\s+{TARGET}{USING}\s+AS\b(?P<rest>.*)",
    "make": rf"CREATE\s+(?P<replace>OR\s+REPLACE\s+)?TABLE\s+{THERE}{TARGET}\s*(?P<rest>\(.*)",
    "insert": rf"INSERT\s+INTO\s+(?:TABLE\s+)?{TARGET}{COLUMNS}(?P<rest>.*)",
    "update": rf"UPDATE\s+{TARGET}\s+SET\b(?P<rest>.*)",
    "delete": rf"DELETE\s+FROM\s+{TARGET}(?P<rest>(?:\s+WHERE\b.*)?\s*;?\s*)",
    "truncate": rf"TRUNCATE\s+(?:TABLE\s+)?{TARGET}{END}",
    "alter": rf"ALTER\s+TABLE\s+{GONE}{TARGET}\s+(?P<rest>(?:ADD|ALTER|CHANGE|DROP|RENAME|SET)\b.*)",
    "merge": rf"MERGE\s+INTO\s+{TARGET}\s+(?P<rest>.*)",
    "drop": rf"DROP\s+TABLE\s+{GONE}{TARGET}{END}",
    "create_view": rf"CREATE\s+VIEW\s+{THERE}{TARGET}{COLUMNS}\s*\bAS\b(?P<rest>.*)",
    "replace_view": rf"CREATE\s+OR\s+REPLACE\s+VIEW\s+{TARGET}{COLUMNS}\s*\bAS\b(?P<rest>.*)",
    "drop_view": rf"DROP\s+VIEW\s+{GONE}{TARGET}{END}",
    "undrop": rf"UNDROP\s+TABLE\s+{TARGET}{END}",
    "history": rf"(?:DESCRIBE|DESC)\s+HISTORY\s+{TARGET}{END}",
    "restore": rf"RESTORE\s+(?:TABLE\s+)?{TARGET}\s+(?:TO\s+)?VERSION\s+AS\s+OF\s+(?P<rest>\d{{1,20}}){END}",
    "describe": rf"COMMENT\s+ON\s+TABLE\s+{TARGET}\s+IS\s+(?P<rest>{TEXT}|NULL){END}",
}
"""Those with a table or a view."""
SCHEMA = rf"(?:lake\s*\.\s*)?(?P<name>{NAME})"
ABOUT_SCHEMAS = {
    "create_schema": rf"CREATE\s+(?:SCHEMA|DATABASE)\s+{THERE}{SCHEMA}"
    rf"(?:\s+COMMENT\s+(?P<rest>{TEXT}))?{END}",
    "drop_schema": rf"DROP\s+(?:SCHEMA|DATABASE)\s+{GONE}{SCHEMA}(?:\s+RESTRICT)?{END}",
    "use": rf"USE\s+(?:(?:SCHEMA|DATABASE)\s+)?{SCHEMA}{END}",
}
WITHOUT_ENGINE = (
    "create_schema", "drop_schema", "undrop", "history", "restore", "describe", "drop", "drop_view", "rename"
)  # fmt: skip
"""What catalog_sql.py does, because it is about more than the rows."""
READING = ("select", "explain", "history")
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
    "create_view": _NO_VIEW, "replace_view": _NO_VIEW, "update": _NO_CHANGE, "delete": _NO_CHANGE,
    "merge": _NO_CHANGE.replace("UPDATE and DELETE", "MERGE"),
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
CHANGES, ABOUT_SCHEMAS = (
    {kind: re.compile(pattern, re.IGNORECASE | re.DOTALL) for kind, pattern in patterns.items()}
    for patterns in (CHANGES, ABOUT_SCHEMAS)
)
EXPLAIN = re.compile(
    r"EXPLAIN\s+(?:(?P<how>ANALYZE|EXTENDED|FORMATTED|COST)\s+)?(?=SELECT\b|WITH\b|FROM\b)(?P<rest>.*)",
    re.I | re.S,
)
INFORMATION = ("schemata", "tables", "columns", "views")
"""What people can read in information_schema. It only has what they may see. See catalog_sql.py."""
COMMENTS = re.compile(r"(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)

# Nobody writes a year or an id as 1,950. The same rule is in chart-data.ts.
PLAIN = re.compile(r"(^|[^a-z])(year|yr|jahr|année|annee|año|anno|id|code|zip)$|[a-z](Year|Id|ID)$")
# Functions that give back one of the values they get.
SAME_VALUE = {
    "any_value", "arg_max", "arg_min", "coalesce", "first", "last", "max", "max_by", "min", "min_by", "mode"
}  # fmt: skip

HELP = (
    "LakeDojo can't run this. It knows SELECT, EXPLAIN, SHOW, DESCRIBE, CREATE TABLE, ALTER TABLE, "
    "DROP TABLE, INSERT, UPDATE, DELETE, MERGE, TRUNCATE, COPY INTO, CREATE VIEW, DROP VIEW, "
    "CREATE SCHEMA and DROP SCHEMA. In a change, write the table or view as schema.table."
)
ONLY_ONE = "Only one statement works here at a time."
NO_SCHEMA = "Write it as schema.table, as in sales.orders."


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
    schema: str = ""
    """The schema of the tables that are written without one, after USE."""
    unless: bool = False
    """IF EXISTS or IF NOT EXISTS: then there can be nothing to do, which is no mistake."""
    nothing: str = ""
    """Why there is nothing to do."""
    information: set[str] = field(default_factory=set)
    """The parts of information_schema that it reads."""
    facts: dict = field(default_factory=dict)
    """What stands in them for this person, as Arrow tables."""
    steps: list[str] = field(default_factory=list)
    """For "alter", what runs one by one."""
    new_name: str = ""
    """For "alter", when the table gets another name."""
    description: str = ""
    left_out: list[str] = field(default_factory=list)
    """What was written and has no effect here."""
    ran_as: str = ""
    """When it was SQL of Databricks that DuckDB doesn't know: how DuckDB got it."""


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


NOT_HERE = re.compile(r"(OPTIMIZE|VACUUM|ANALYZE\s+TABLE|GRANT|REVOKE|REFRESH\s+TABLE|CACHE\s+TABLE)\b", re.I)
_ACCESS = "Access is not given in SQL here. Choose who may use a schema on its page in the catalog."
_BY_ITSELF = "This isn't needed here, so you can leave it out."
WHY_NOT = {
    "OPTIMIZE": _BY_ITSELF,
    "VACUUM": "An admin chooses on the Backups page how long earlier versions of tables stay.",
    "ANALYZE TABLE": _BY_ITSELF,
    "GRANT": _ACCESS,
    "REVOKE": _ACCESS,
    "REFRESH TABLE": _BY_ITSELF,
    "CACHE TABLE": _BY_ITSELF,
}


def understand(sql: str, views: Places | None = None, start: str = "", schema: str = "") -> Statement:
    """With `views`, its sql reads what stands for them. `start` goes before the names of its places, and
    `schema` is where the tables are that are written without one."""
    try:
        statement = _understand(sql, views or {}, schema)
    except RecursionError:
        raise LakeError("This query is nested too deeply.") from None
    statement.text, statement.schema = sql, schema
    if start:
        for table in statement.outside:
            statement.sql = statement.sql.replace(
                f'temp.main."{table.place}"', f'temp.main."{start}{table.place}"'
            )
            table.place = start + table.place
    return statement


def _understand(sql: str, views: Places, schema: str) -> Statement:
    if len(split(sql)) > 1:
        raise LakeError(ONLY_ONE)
    body = sql[COMMENTS.match(sql).end() :]
    if not body.strip(" \n\t;"):
        raise LakeError("There is nothing to run.")
    for kind, pattern in CHANGES.items():
        if found := pattern.fullmatch(body):
            return _change(kind, found, views, schema)
    for kind, pattern in ABOUT_SCHEMAS.items():
        if found := pattern.fullmatch(body):
            return _about_schema(kind, found)
    if word := NOT_HERE.match(body):
        raise LakeError(WHY_NOT[re.sub(r"\s+", " ", word[0]).upper()])
    if re.match(r"COPY\s+INTO\b", body, re.IGNORECASE):
        return _copy(body, schema)
    if re.match(r"SHOW\b", body, re.IGNORECASE):
        if not (asked := read_show(body, schema)):
            raise LakeError(HELP)
        sql = asked
    if found := EXPLAIN.fullmatch(body):
        statement = Statement("explain", "", schema=schema)
        rest = _check_select(found["rest"], statement, views)
        statement.sql = f"EXPLAIN {'ANALYZE ' if (found['how'] or '').upper() == 'ANALYZE' else ''}{rest}"
        return statement
    sql = re.sub(r"(?i)\A(DESCRIBE|DESC)\s+(TABLE\s+)?EXTENDED\s+", "DESCRIBE ", sql.lstrip())
    statement = Statement("select", sql, schema=schema)
    statement.sql = _check_select(sql, statement, views)
    return statement


def _about_schema(kind: str, found: re.Match) -> Statement:
    parts = found.groupdict()
    statement = Statement(kind, "", schema=plain(found["name"]).lower(), unless=bool(parts.get("unless")))
    statement.new_name = statement.schema
    statement.description = _text(parts.get("rest"))
    return statement


def _text(written: str | None) -> str:
    return "" if not written or written.upper() == "NULL" else written[1:-1].replace("''", "'")[:2000]


def _target(found: re.Match, schema: str) -> tuple[str, str]:
    # The groups with a name come in between, so take them by their place in NAME.
    schema_name, table = (part and plain(part).lower() for part in _names(found))
    if not (schema_name or schema):
        raise LakeError(NO_SCHEMA)
    return schema_name or schema, table


def _names(found: re.Match) -> list[str | None]:
    named = set(found.re.groupindex.values())
    return [found[number] for number in range(1, found.re.groups + 1) if number not in named][:2]


def _change(kind: str, found: re.Match, views: Places, default: str) -> Statement:
    schema, table = _target(found, default)
    target = f"lake.{quote(schema)}.{quote(table)}"
    parts = found.groupdict()
    rest, columns = parts.get("rest") or "", parts.get("columns") or ""
    statement = Statement(kind, "", target=(schema, table), rest=rest, schema=default)
    statement.unless = bool(parts.get("unless"))
    if kind == "drop":
        statement.sql = f"DROP TABLE {target}"
        return statement
    if kind == "history":
        statement.reads, statement.target = {statement.target}, None
        return statement
    if kind == "describe":
        statement.description = _text(rest)
        return statement
    if kind in ("drop_view", "undrop", "restore"):
        return statement
    if kind == "truncate":
        statement.kind, statement.sql = "delete", f"DELETE FROM {target}"
        return statement
    if kind == "make":
        return _make(statement, target, bool(parts["replace"]))
    if kind == "alter":
        alter = read_alter(rest, schema)
        statement.steps = [f"ALTER TABLE {target} {step}" for step in alter.steps]
        statement.new_name, statement.left_out = alter.new_name, alter.left_out
        if alter.new_name:
            statement.kind = "rename"
        return statement
    if kind == "merge":
        return _merge(statement, target, read_merge(rest), views)
    if default and kind in ("create_view", "replace_view"):
        # It runs later, where nobody has said USE.
        inside = Statement(kind, "")
        _check_select(rest, inside, views)
    statement.columns = [plain(part) for part in columns.strip("()").split(",") if part.strip()]
    # The same text means the same thing after SELECT as it does in the change.
    before = {"update": "SELECT ", "delete": "SELECT 1 "}.get(kind, "")
    # `rest` stays as it was written, and `sql` is what runs.
    rest = _check_select(before + rest, statement, views)[len(before) :]
    if statement.asks and kind in ASKS_NOT:
        raise LakeError(ASKS_NOT[kind])
    if statement.information and kind in ("create_view", "replace_view"):
        raise LakeError("A view can't read information_schema, because that is different for each person.")
    for table in statement.outside:
        table.first_rows = False
    statement.rows = rest if kind in ("create", "replace", "insert") else ""
    if kind in ("replace", "create_view", "replace_view"):
        statement.sql = rest
        return statement
    named = f"({', '.join(map(quote, statement.columns))})" if statement.columns else ""
    start = {
        "create": f"CREATE TABLE {target} AS",
        "insert": f"INSERT INTO {target} {named}",
        "update": f"UPDATE {target} SET",
        "delete": f"DELETE FROM {target}",
    }[kind]
    statement.sql = f"{start} {rest}"
    return statement


def _make(statement: Statement, target: str, replace: bool) -> Statement:
    columns = read_columns(statement.rest)
    statement.description, statement.left_out = columns.description, columns.left_out
    if replace:
        if any(filled for _, _, filled in columns.columns):
            statement.left_out = [*statement.left_out, "NOT NULL"]
        statement.kind, statement.sql = "replace", columns.as_select()
        statement.rows = statement.rest = statement.sql
    else:
        statement.sql = f"CREATE TABLE {target} ({columns.for_create()})"
    return statement


def _merge(statement: Statement, target: str, merge: Merge, views: Places) -> Statement:
    before = "SELECT * FROM "
    source = _check_select(before + merge.source, statement, views)[len(before) :]
    outside = statement.outside

    def check(expression: str) -> str:
        """Between brackets it can only be one value."""
        checked = _check_select(f"SELECT ({expression}\n)", statement, views)[len("SELECT ") :]
        if statement.outside:
            raise LakeError("In a MERGE, a table of another database can only be the source after USING.")
        return checked

    parts = [f"MERGE INTO {target} AS {quote(merge.alias or statement.target[1])}", f"USING {source}"]
    parts.append(f"ON {check(merge.on)}")
    for when in merge.whens:
        parts.append(f"WHEN {when.head}{f' AND {check(when.condition)}' if when.condition else ''} THEN")
        values = [check(value) for value in when.values]
        columns = list(map(quote, when.columns))
        match when.does:
            case "delete":
                parts.append("DELETE")
            case "update *":
                parts.append("UPDATE BY NAME")
            case "insert *":
                parts.append("INSERT BY NAME")
            case "update":
                sets = ", ".join(f"{one} = {value}" for one, value in zip(columns, values, strict=True))
                parts.append(f"UPDATE SET {sets}")
            case "insert":
                parts.append(f"INSERT ({', '.join(columns)}) VALUES ({', '.join(values)})")
    if statement.asks:
        raise LakeError(ASKS_NOT["merge"])
    statement.outside, statement.ran_as = outside, ""
    for table in outside:
        table.first_rows = False
    statement.sql = "\n".join(parts)
    return statement


def _copy(body: str, default: str) -> Statement:
    """Only LakeDojo has this statement, so it never reaches DuckDB."""
    if not (found := COPY.fullmatch(body)):
        raise LakeError(COPY_HELP)
    statement = Statement("copy", body, target=_target(found, default), rest=found["rest"])
    statement.new_by = plain(found["by"])
    statement.key = [plain(name) for name in re.findall(NAME, found["key"])]
    _check_select(f"SELECT * FROM {statement.rest}", statement)
    return statement


def _parse(sql: str) -> dict:
    with _parser_lock:
        return json.loads(_parser.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])


def _check_select(sql: str, statement: Statement, views: Places | None = None) -> str:
    """Gives back the SQL to run, where views and tables of other databases have a place here."""
    parsed = _parse(sql)
    if parsed["error"] or any(
        is_foreign(node["function_name"], [one["expression"] for one in node.get("arguments") or []])
        for node in _calls(parsed["statements"])
    ):
        # Perhaps it is as people write it in Databricks.
        if (other := translate(sql)) and not (again := _parse(other))["error"]:
            sql, parsed, statement.ran_as = other, again, other
    if parsed["error"]:
        if parsed["error_type"] == "not implemented":
            raise LakeError(HELP)
        message, position = parsed["error_message"], parsed.get("position")
        line = f"Line {sql.count(chr(10), 0, int(position)) + 1}: " if position else ""
        raise LakeError(f"{line}{message}")
    if len(parsed["statements"]) != 1:
        raise LakeError(ONLY_ONE)
    _walk(parsed["statements"][0], frozenset(), statement)
    places = dict(views or {})
    places |= {("information_schema", one): f"information_{one}" for one in statement.information}
    statement.outside, sql = find(parsed["statements"][0], sql, places)
    return sql


def _calls(node):
    if isinstance(node, list):
        for part in node:
            yield from _calls(part)
    elif isinstance(node, dict):
        if node.get("class") == "FUNCTION" and not node.get("is_operator"):
            yield node
        for part in node.values():
            yield from _calls(part)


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
            _read_table(node, named, statement)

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


def _read_table(node: dict, named: frozenset[str], statement: Statement) -> None:
    path = node["qualified_name"]["path"]
    if is_outside(path):
        return
    path = own_path(path)
    if len(path) == 1 and path[0] in named:
        return
    if len(path) == 1 and statement.schema:
        path = [statement.schema, path[0]]
        # For what looks for views in here. In the text it still stands without a schema.
        node["qualified_name"]["path"], node["alone"] = (
            [statement.schema, node["qualified_name"]["path"][0]],
            True,
        )
    if len(path) != 2:
        raise LakeError(
            f'Can\'t find the table "{".".join(path)}". '
            "Write it as schema.table, as in sales.orders, "
            "or as connection.schema.table for another database."
        )
    if path[0] == "information_schema":
        if path[1] not in INFORMATION:
            raise LakeError(f"information_schema has {', '.join(INFORMATION)} here.")
        statement.information.add(path[1])
        return
    statement.reads.add((path[0], path[1]))
