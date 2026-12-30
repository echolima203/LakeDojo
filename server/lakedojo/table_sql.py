"""The parts of statements that make and change tables: CREATE TABLE with columns, ALTER TABLE and MERGE.

DuckDB only shows us the parts of a SELECT. So for these we take the text apart ourselves, and write the
statement that runs from the parts that we know. An expression in it, such as a condition, is checked as
a SELECT by statement.py before it goes back in. What we don't recognise is refused.
"""

import re
from dataclasses import dataclass, field

import duckdb
import sqlglot
from sqlglot import exp

from .lake import LakeError, quote, text

PART = r'(?:"[^"]+"|`[^`]+`|[A-Za-z_]\w*)'
TEXT = r"'(?:[^']|'')*'"
KIND = re.compile(r'[\w\s(),\[\]"]+')

COLUMNS_HELP = (
    "Write the columns of a new table with their types: CREATE TABLE sales.orders (id BIGINT, city STRING, "
    "total DECIMAL(10, 2), day DATE)."
)
ALTER_HELP = """ALTER TABLE can do this:
ALTER TABLE sales.orders ADD COLUMN note STRING
ALTER TABLE sales.orders RENAME COLUMN note TO remark
ALTER TABLE sales.orders ALTER COLUMN amount TYPE BIGINT
ALTER TABLE sales.orders DROP COLUMN remark
ALTER TABLE sales.orders RENAME TO old_orders"""
MERGE_HELP = """MERGE needs a table, a source, how they match and what to do:
MERGE INTO sales.orders AS t USING sales.new_orders AS s ON t.id = s.id
WHEN MATCHED THEN UPDATE SET *
WHEN NOT MATCHED THEN INSERT *"""


def plain(name: str) -> str:
    return name.strip().strip('"`')


# Columns with types


@dataclass
class Columns:
    columns: list[tuple[str, str, bool]] = field(default_factory=list)
    """Name, type for DuckDB, and whether it can't be empty."""
    description: str = ""
    left_out: list[str] = field(default_factory=list)

    def for_create(self) -> str:
        return ", ".join(
            f"{quote(name)} {kind}{' NOT NULL' if filled else ''}" for name, kind, filled in self.columns
        )

    def as_select(self) -> str:
        """The same columns, without a row."""
        return (
            f"SELECT {', '.join(f'NULL::{kind} AS {quote(name)}' for name, kind, _ in self.columns)} LIMIT 0"
        )


# What Databricks does with these has no meaning here, and a table works without them.
HARMLESS = {
    exp.FileFormatProperty: "",
    exp.PartitionedByProperty: "PARTITIONED BY",
    exp.ClusteredByProperty: "CLUSTERED BY",
    exp.Cluster: "CLUSTER BY",
    exp.Property: "TBLPROPERTIES",
}
COLUMN_EXTRAS = {
    exp.CommentColumnConstraint: "COMMENT of a column",
    exp.PrimaryKeyColumnConstraint: "PRIMARY KEY",
    exp.UniqueColumnConstraint: "UNIQUE",
}


def read_columns(rest: str) -> Columns:
    """`rest` is what comes after the name in CREATE TABLE, starting with the bracket."""
    for dialect in ("databricks", "duckdb"):
        try:
            made = sqlglot.parse(f"CREATE TABLE t {rest}", read=dialect)
        except (sqlglot.errors.SqlglotError, RecursionError):
            continue
        if len(made) == 1 and isinstance(made[0], exp.Create) and isinstance(made[0].this, exp.Schema):
            break
    else:
        raise LakeError(COLUMNS_HELP)
    [made], found = made, Columns()
    if made.expression:
        raise LakeError("With columns there can't be a SELECT. Use CREATE TABLE schema.table AS SELECT ...")
    left_out = []
    for column in made.this.expressions:
        if isinstance(column, exp.Constraint | exp.PrimaryKey | exp.ForeignKey):
            left_out.append("PRIMARY KEY" if isinstance(column, exp.PrimaryKey) else "CONSTRAINT")
            continue
        if not isinstance(column, exp.ColumnDef) or not column.args.get("kind"):
            raise LakeError(COLUMNS_HELP)
        filled = False
        for constraint in column.args.get("constraints") or []:
            if isinstance(constraint.kind, exp.NotNullColumnConstraint):
                filled = not constraint.kind.args.get("allow_null")
            elif type(constraint.kind) in COLUMN_EXTRAS:
                left_out.append(COLUMN_EXTRAS[type(constraint.kind)])
            else:
                raise LakeError(
                    f"The column {column.name} can only have a name, a type and NOT NULL here. "
                    "Give its values when you add rows."
                )
        found.columns.append((column.name, _kind(column.args["kind"], column.name), filled))
    names = [name.lower() for name, _, _ in found.columns]
    if not names:
        raise LakeError(COLUMNS_HELP)
    if repeated := next((name for name in names if names.count(name) > 1), None):
        raise LakeError(f'Two columns are called "{repeated}". Give one of them another name.')
    for one in made.args["properties"].expressions if made.args.get("properties") else []:
        if isinstance(one, exp.SchemaCommentProperty):
            found.description = one.this.name[:2000]
        elif type(one) in HARMLESS:
            left_out.append(HARMLESS[type(one)])
        else:
            raise LakeError(f"This part of CREATE TABLE doesn't work here: {one.sql('databricks')}")
    found.left_out = sorted({one for one in left_out if one})
    return found


def _kind(node: exp.Expression, column: str) -> str:
    kind = node.sql(dialect="duckdb")
    if not isinstance(node, exp.DataType) or not KIND.fullmatch(kind):
        raise LakeError(f"The type of the column {column} doesn't work here. {COLUMNS_HELP}")
    return kind


# ALTER TABLE


@dataclass
class Alter:
    steps: list[str] = field(default_factory=list)
    """What comes after ALTER TABLE, one by one."""
    new_name: str = ""
    left_out: list[str] = field(default_factory=list)


ADD = re.compile(r"ADD\s+(?:COLUMNS?\b\s*)?(?P<rest>.*)", re.I | re.S)
DROP = re.compile(rf"DROP\s+COLUMNS?\s+(?P<names>{PART}|\(\s*{PART}(?:\s*,\s*{PART})*\s*\))", re.I)
RENAME = re.compile(rf"RENAME\s+COLUMN\s+({PART})\s+TO\s+({PART})", re.I)
RENAME_TABLE = re.compile(rf"RENAME\s+TO\s+(?:({PART})\s*\.\s*)?({PART})", re.I)
TYPE = re.compile(
    rf"(?:ALTER|CHANGE)\s+(?:COLUMN\s+)?({PART})\s+(?:SET\s+DATA\s+)?TYPE\s+(?P<kind>.+)", re.I | re.S
)
FILLED = re.compile(rf"(?:ALTER|CHANGE)\s+(?:COLUMN\s+)?({PART})\s+(SET|DROP)\s+NOT\s+NULL", re.I)


def read_alter(rest: str, schema: str) -> Alter:
    rest = _without_comments(rest)
    if found := RENAME_TABLE.fullmatch(rest):
        if found[1] and plain(found[1]).lower() != schema:
            raise LakeError("A table stays in its schema. Copy it with CREATE TABLE ... AS SELECT instead.")
        return Alter(new_name=plain(found[2]).lower())
    if found := RENAME.fullmatch(rest):
        return Alter([f"RENAME COLUMN {quote(plain(found[1]))} TO {quote(plain(found[2]))}"])
    if found := FILLED.fullmatch(rest):
        return Alter([f"ALTER COLUMN {quote(plain(found[1]))} {found[2].upper()} NOT NULL"])
    if found := TYPE.fullmatch(rest):
        columns = read_columns(f"({quote(plain(found[1])).replace(chr(34), '`')} {found['kind']})").columns
        if len(columns) == 1 and not columns[0][2]:
            return Alter([f"ALTER COLUMN {quote(columns[0][0])} TYPE {columns[0][1]}"])
    if found := DROP.fullmatch(rest):
        names = [plain(name) for name in re.findall(PART, found["names"])]
        return Alter([f"DROP COLUMN {quote(name)}" for name in names])
    if (found := ADD.fullmatch(rest)) and not re.match(
        r"(CONSTRAINT|PARTITION|PRIMARY)\b", found["rest"], re.I
    ):
        text = found["rest"]
        added = read_columns(text if text.startswith("(") else f"({text})")
        if any(filled for _, _, filled in added.columns):
            raise LakeError("A new column is empty in the rows that are there, so it can't be NOT NULL.")
        return Alter(
            [f"ADD COLUMN {quote(name)} {kind}" for name, kind, _ in added.columns], left_out=added.left_out
        )
    raise LakeError(ALTER_HELP)


def _without_comments(sql: str) -> str:
    text, tokens = sql.encode(), duckdb.tokenize(sql)
    ends = [start for start, _ in tokens[1:]] + [len(text)]
    kept = [
        text[start:end].decode()
        for (start, kind), end in zip(tokens, ends, strict=True)
        if kind != duckdb.token_type.comment
    ]
    return " ".join("".join(kept).strip(" \n\t;").split("\n"))


# MERGE


@dataclass
class When:
    head: str
    """MATCHED, NOT MATCHED or NOT MATCHED BY SOURCE."""
    condition: str
    does: str
    """update, insert, delete, or the first two with * for all columns."""
    columns: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)


@dataclass
class Merge:
    alias: str
    source: str
    on: str
    whens: list[When]


@dataclass
class _Token:
    text: str
    depth: int
    start: int
    end: int

    @property
    def word(self) -> str:
        return self.text.upper()


class _Words:
    """A text in tokens. A part of it is again the text as it was written."""

    def __init__(self, sql: str) -> None:
        self.text = sql.encode()
        found = duckdb.tokenize(sql)
        ends = [start for start, _ in found[1:]] + [len(self.text)]
        self.tokens, depth = [], 0
        for (start, kind), end in zip(found, ends, strict=True):
            if kind == duckdb.token_type.comment:
                continue
            # Some signs come together, such as ")," in one token.
            written = self.text[start:end].decode()
            for piece in self._pieces(written, kind):
                at = start + len(written[: piece[0]].encode())
                word = piece[1]
                closes = word in (")", "]", "}") or word.upper() == "END"
                if closes:
                    depth -= 1
                if depth < 0:
                    raise LakeError(MERGE_HELP)
                self.tokens.append(_Token(word, depth, at, at + len(word.encode())))
                if word in ("(", "[", "{") or word.upper() == "CASE":
                    depth += 1

    @staticmethod
    def _pieces(written: str, kind) -> list[tuple[int, str]]:
        if kind != duckdb.token_type.operator:
            return [(0, written.strip())]
        return [(m.start(), m[0]) for m in re.finditer(r"[()\[\]{},;*.]|[^\s()\[\]{},;*.]+", written)]

    def between(self, first: int, last: int) -> str:
        """The text of the tokens from first up to, but not with, last."""
        if last <= first:
            raise LakeError(MERGE_HELP)
        return self.text[self.tokens[first].start : self.tokens[last - 1].end].decode()

    def find(self, words: str, start: int, end: int | None = None) -> int:
        end = len(self.tokens) if end is None else end
        for place in range(start, end):
            if self.tokens[place].word == words and self.tokens[place].depth == 0:
                return place
        return -1

    def split(self, first: int, last: int, depth: int) -> list[tuple[int, int]]:
        parts, start = [], first
        for place in range(first, last):
            if self.tokens[place].text == "," and self.tokens[place].depth == depth:
                parts.append((start, place))
                start = place + 1
        return [*parts, (start, last)]


def read_merge(rest: str) -> Merge:
    """`rest` is what comes after the name of the table."""
    words = _Words(rest)
    tokens = words.tokens
    while tokens and tokens[-1].text == ";":
        tokens.pop()
    using = words.find("USING", 0)
    on = words.find("ON", using + 1) if using >= 0 else -1
    first = words.find("WHEN", on + 1) if on >= 0 else -1
    if first < 0:
        raise LakeError(MERGE_HELP)
    alias = [token.text for token in tokens[:using] if token.word != "AS"]
    if len(alias) > 1 or (alias and not re.fullmatch(PART, alias[0])):
        raise LakeError(MERGE_HELP)
    starts = [first]
    while (after := words.find("WHEN", starts[-1] + 1)) >= 0:
        starts.append(after)
    ends = [*starts[1:], len(tokens)]
    return Merge(
        plain(alias[0]) if alias else "",
        words.between(using + 1, on),
        words.between(on + 1, first),
        [_when(words, start + 1, end) for start, end in zip(starts, ends, strict=True)],
    )


def _when(words: _Words, start: int, end: int) -> When:
    tokens = words.tokens
    then = words.find("THEN", start, end)
    if then < 0:
        raise LakeError(MERGE_HELP)
    also = words.find("AND", start, then)
    head = " ".join(token.word for token in tokens[start : also if also >= 0 else then])
    head = "NOT MATCHED" if head == "NOT MATCHED BY TARGET" else head
    if head not in ("MATCHED", "NOT MATCHED", "NOT MATCHED BY SOURCE"):
        raise LakeError(MERGE_HELP)
    condition = words.between(also + 1, then) if also >= 0 else ""
    does = [token.word for token in tokens[then + 1 : end]]
    if does == ["DELETE"] and head != "NOT MATCHED":
        return When(head, condition, "delete")
    if does == ["UPDATE", "SET", "*"] and head == "MATCHED":
        return When(head, condition, "update *")
    if does == ["INSERT", "*"] and head == "NOT MATCHED":
        return When(head, condition, "insert *")
    if does[:2] == ["UPDATE", "SET"] and head != "NOT MATCHED":
        found = When(head, condition, "update")
        for first, last in words.split(then + 3, end, 0):
            equals = words.find("=", first, last)
            if equals < 0:
                raise LakeError(MERGE_HELP)
            found.columns.append(_column(words.between(first, equals)))
            found.values.append(words.between(equals + 1, last))
        return found
    if does[:2] == ["INSERT", "("] and does[-1] == ")" and head == "NOT MATCHED":
        values = words.find("VALUES", then, end)
        if values > 0 and tokens[values - 1].text == ")" and tokens[values + 1].text == "(":
            found = When(head, condition, "insert")
            found.columns = [_column(words.between(*part)) for part in words.split(then + 3, values - 1, 1)]
            found.values = [words.between(*part) for part in words.split(values + 2, end - 1, 1)]
            if len(found.columns) != len(found.values):
                raise LakeError("INSERT in this MERGE has not as many values as columns.")
            return found
    raise LakeError(MERGE_HELP)


def _column(written: str) -> str:
    """The column of the table, without the name of the table before it."""
    if not (found := re.fullmatch(rf"(?:{PART}\s*\.\s*)?({PART})", written)):
        raise LakeError(f"{written} is not the name of a column.")
    return plain(found[1])


# SHOW


def read_show(body: str, schema: str) -> str | None:
    """The same question for information_schema, which only has what the person may see."""
    body = _without_comments(body)
    like = rf"(?:\s+(?:LIKE\s+)?(?P<like>{TEXT}))?"
    if found := re.fullmatch(rf"SHOW\s+(?:SCHEMAS|DATABASES){like}", body, re.I):
        condition = _like("schema_name", found)
        return f"SELECT schema_name AS schema FROM information_schema.schemata{condition} ORDER BY 1"
    where = rf"(?:\s+(?:IN|FROM)\s+(?:lake\s*\.\s*)?(?P<schema>{PART}))?"
    if found := re.fullmatch(rf"SHOW\s+(?P<what>TABLES|VIEWS){where}{like}", body, re.I):
        chosen = plain(found["schema"]).lower() if found["schema"] else schema
        parts = [f"table_schema = {text(chosen)}"] if chosen else []
        if found["what"].upper() == "VIEWS":
            parts.append("table_type = 'VIEW'")
        condition = _like("table_name", found, parts)
        return (
            "SELECT table_schema AS schema, table_name AS name, lower(table_type) AS kind "
            f"FROM information_schema.tables{condition} ORDER BY 1, 2"
        )
    table = rf"(?:lake\s*\.\s*)?(?:(?P<schema>{PART})\s*\.\s*)?(?P<table>{PART})"
    if found := re.fullmatch(rf"SHOW\s+COLUMNS\s+(?:IN|FROM)\s+{table}", body, re.I):
        chosen = plain(found["schema"]).lower() if found["schema"] else schema
        if not chosen:
            raise LakeError("Write the table as schema.table, as in sales.orders.")
        return f"DESCRIBE {quote(chosen)}.{quote(plain(found['table']).lower())}"
    return None


def _like(column: str, found: re.Match, parts: list[str] | None = None) -> str:
    parts = list(parts or [])
    if found["like"]:
        choices = [f"'{one}'" for one in found["like"][1:-1].replace("*", "%").split("|")]
        parts.append(f"({' OR '.join(f'{column} ILIKE {one}' for one in choices)})")
    return f" WHERE {' AND '.join(parts)}" if parts else ""
