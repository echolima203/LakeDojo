"""Writes the rows of a LakeDojo table into a table of another PostgreSQL database.

Everything is one transaction. The rows first go to a temporary table there, and only when all of them
have arrived and fit does the target change. Whoever reads the target sees the old rows or the new ones,
and a run that fails leaves the old ones. The target itself is never dropped, emptied with TRUNCATE (its
readers would have to wait) or altered, so its policies, permissions and indexes stay.

Nothing here checks who is asking: callers must check access first.
"""

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

import duckdb
import psycopg
from psycopg import sql

from . import remote_postgresql, remote_supabase
from .lake import LakeError, quote, text
from .remote import Remote
from .remote_base import RemoteError

BATCH = 20_000
LOCK_SECONDS = 60
ROWS = sql.SQL("pg_temp.lakedojo_rows")
# Not with a LIMIT: PostgreSQL then hopes to find one soon, and takes hours when there is none.
DOUBLE = sql.SQL("SELECT count(*) FROM ({} GROUP BY {} HAVING count(*) > 1) found")

SIGN_IN = {
    "postgresql": lambda remote, minutes: remote_postgresql.sign_in(
        remote, minutes, read_only=False, options="", prepare_threshold=None
    ),
    "supabase": lambda remote, minutes: remote_supabase.sign_in(remote, minutes, read_only=False),
}
"""The kinds that can be written to. Neither sends options, because poolers don't pass them on."""

WHOLE = {
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
    "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
}  # fmt: skip
TEXTS = {"text", "varchar", "bpchar", "citext"}
FITS = {
    "bool": {"BOOLEAN"},
    "int2": WHOLE,
    "int4": WHOLE,
    "int8": WHOLE,
    "numeric": WHOLE | {"DECIMAL"},
    "float4": {"FLOAT"},
    "float8": {"FLOAT", "DOUBLE"},
    "date": {"DATE"},
    "time": {"TIME"},
    "timestamp": {"TIMESTAMP", "TIMESTAMP_S", "TIMESTAMP_MS"},
    "timestamptz": {"TIMESTAMP WITH TIME ZONE"},
    "bytea": {"BLOB"},
    "uuid": {"UUID", "VARCHAR"},
    "json": {"JSON", "VARCHAR"},
    "jsonb": {"JSON", "VARCHAR"},
    "enum": {"ENUM", "VARCHAR"},
} | dict.fromkeys(TEXTS, {"VARCHAR", "ENUM"})
"""For each type of PostgreSQL, what can go in it without losing anything. PostgreSQL itself refuses a
number that is too large and a text that is no UUID, JSON or value of the enum."""

TABLES = """
    SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND n.nspname = ANY(%s)
        AND has_schema_privilege(n.oid, 'USAGE') AND has_any_column_privilege(c.oid, 'INSERT')
    ORDER BY 1, 2 LIMIT 5000"""
TABLE = """
    SELECT c.oid, c.relkind::text, c.relkind IN ('r', 'p') AND row_security_active(c.oid),
        ARRAY(SELECT p FROM unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE']) p
            WHERE NOT CASE p WHEN 'DELETE' THEN has_table_privilege(c.oid, p)
                ELSE has_any_column_privilege(c.oid, p) END),
        ARRAY(SELECT conrelid::regclass::text FROM pg_constraint WHERE contype = 'f'
            AND confrelid = c.oid AND conrelid <> c.oid AND confdeltype IN ('c', 'n', 'd') ORDER BY 1)
    FROM pg_class c WHERE c.relnamespace = %s AND c.relname = %s"""
COLUMNS = """
    SELECT a.attname, CASE WHEN t.typtype = 'e' THEN 'enum'
            WHEN t.typnamespace = 'pg_catalog'::regnamespace OR t.typname = 'citext' THEN t.typname
            ELSE '' END,
        format_type(a.atttypid, a.atttypmod), format_type(a.atttypid, -1), a.atttypmod >= 0,
        a.attnotnull, a.atthasdef OR a.attidentity <> '', a.attidentity = 'a', a.attgenerated <> '',
        coalesce(a.attnum = ANY(i.indkey), false)
    FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_index i ON i.indrelid = a.attrelid AND i.indisprimary
    WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"""


class Unsure(LakeError):
    """Nobody knows whether the rows were saved."""


@dataclass
class Target:
    schema: str
    table: str
    mode: Literal["replace", "update"]
    key: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return f"{self.schema}.{self.table}"


@dataclass(frozen=True)
class Column:
    name: str
    kind: str
    """The name of the type in FITS. Empty for a type that LakeDojo doesn't know."""
    type: str
    """As PostgreSQL writes it, such as numeric(10,2)."""
    wide: str
    """The same type without its limits."""
    limited: bool
    required: bool
    filled: bool
    """PostgreSQL gives it a value by itself."""
    always: bool
    """An identity that can't be updated."""
    computed: bool
    primary: bool

    @property
    def waiting_type(self) -> sql.SQL:
        """In the temporary table, without a limit: PostgreSQL would quietly round what is too long."""
        return sql.SQL("text" if self.kind in TEXTS - {"citext"} else self.wide)


@dataclass(frozen=True)
class _Table:
    id: int
    kind: str
    policies: bool
    """Row level security counts for this account."""
    missing: tuple[str, ...]
    """The permissions that this account doesn't have."""
    emptied_with_it: tuple[str, ...]
    """Tables whose rows go, or lose their link, when a row here is deleted."""
    columns: tuple[Column, ...]


def open_writer(remote: Remote, schemas: list[str], minutes: float = 1) -> "Writer":
    """Only for a connection that an admin made for writing. `schemas` are the ones it may write in."""
    if remote.kind not in SIGN_IN or not schemas:
        raise LakeError(f"{remote.name} can only be used to read.")
    try:
        con = SIGN_IN[remote.kind](remote, minutes)
    except ConnectionError as error:
        why = f": {error}" if remote.for_admin else ". An admin can see why on its page."
        raise LakeError(f"Can't connect to {remote.name}{why}") from None
    writer = Writer(remote.name, con, schemas)
    try:
        with writer._errors():
            # For this transaction only: a setting for longer could stay behind in a pooler.
            con.execute(f"SET LOCAL statement_timeout = {int(minutes * 60_000)}")
            con.execute(f"SET LOCAL lock_timeout = '{LOCK_SECONDS}s'")
            con.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
            con.execute("SET LOCAL datestyle = 'ISO, YMD'")
            # Instead of quietly leaving out the rows that a policy hides.
            con.execute("SET LOCAL row_security = off")
    except BaseException:
        con.close()
        raise
    return writer


class Writer(remote_postgresql.Session):
    def __init__(self, name: str, con: psycopg.Connection, schemas: list[str]) -> None:
        super().__init__(name, con)
        self.schemas = schemas

    def __exit__(self, *_) -> None:
        with contextlib.suppress(psycopg.Error):
            self.con.rollback()
        super().__exit__()

    def check(self) -> None:
        """Whether the account can write there at all."""
        for schema in self.schemas:
            self._schema_id(schema)
        with self._errors():
            query = "SELECT has_database_privilege(current_database(), 'TEMP')"
            if not self.con.execute(query).fetchone()[0]:
                raise LakeError(
                    f"{self.name}: this account can't make temporary tables. LakeDojo needs one to check "
                    "all rows before it changes anything. GRANT TEMPORARY ON DATABASE allows it."
                )

    def tables(self) -> list[dict]:
        """The tables that can be filled."""
        with self._errors():
            found = self.con.execute(TABLES, [self.schemas]).fetchall()
        return [{"schema": schema, "name": name} for schema, name in found]

    def columns(self, table: dict) -> list[dict]:
        """The columns that can be filled, and whether they are in the primary key."""
        found = self._look(Target(table["schema"], table["name"], "update"))
        return [{"name": c.name, "type": c.type, "key": c.primary} for c in found.columns if not c.computed]

    def send(self, rows: duckdb.DuckDBPyRelation, target: Target, go_on: Callable[[], None]) -> dict:
        """Returns how many rows were sent and what they changed. `go_on` raises when it must stop."""
        seen = self._look(target)
        _check_table(self.name, seen, target)
        pairs = _pair(rows, seen, target)
        columns = [column for _, _, column in pairs]
        key = [column for column in columns if column.name in target.key]
        with self._errors():
            self.con.execute(
                sql.SQL("CREATE TEMPORARY TABLE lakedojo_rows ({}) ON COMMIT DROP").format(
                    sql.SQL(", ").join(
                        sql.SQL("{} {}").format(sql.Identifier(c.name), c.waiting_type) for c in columns
                    )
                )
            )
            count = self._fill(rows, pairs, go_on)
            self.con.execute(sql.SQL("ANALYZE {}").format(ROWS))
        self._check_rows(columns, key)
        go_on()
        place = sql.Identifier(target.schema, target.table)
        with self._errors():
            # Others can go on reading, but not writing. From here on it takes only a moment.
            self.con.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(place))
        if self._look(target) != seen:
            raise LakeError(f"{target.path} was changed while the rows were on their way. Run it again.")
        if seen.kind == "r":
            place = sql.SQL("ONLY {}").format(place)
        with self._errors(target):
            if target.mode == "replace":
                done = self._replace(place, target, columns, count)
            else:
                done = self._update(place, target, columns, key)
        go_on()
        self._commit(target)
        return {"rows": count, **done}

    def _schema_id(self, schema: str) -> int:
        if schema not in self.schemas:
            raise LakeError(f"{self.name} may not write in the schema {schema}. An admin can allow it.")
        with self._errors():
            query = "SELECT oid, has_schema_privilege(oid, 'USAGE') FROM pg_namespace WHERE nspname = %s"
            found = self.con.execute(query, [schema]).fetchone()
        if not found:
            raise LakeError(f"{self.name} has no schema {schema}. Capitals count.")
        if not found[1]:
            raise LakeError(f"{self.name}: this account may not use the schema {schema}.")
        return found[0]

    def _look(self, target: Target) -> _Table:
        schema = self._schema_id(target.schema)
        with self._errors():
            found = self.con.execute(TABLE, [schema, target.table]).fetchone()
            if not found:
                raise LakeError(
                    f"{self.name} has no table {target.path}. Make it there first: LakeDojo only fills it."
                )
            columns = self.con.execute(COLUMNS, [found[0]]).fetchall()
        oid, kind, policies, missing, others = found
        return _Table(
            oid, kind, policies, tuple(missing), tuple(others), tuple(Column(*one) for one in columns)
        )

    def _fill(self, rows: duckdb.DuckDBPyRelation, pairs: list[tuple], go_on: Callable[[], None]) -> int:
        """Lets DuckDB write the lines that COPY reads, which is much faster than Python."""
        cells = [f"coalesce({_cell(name, kind, column)}, '\\N')" for name, kind, column in pairs]
        line = " || chr(9) || ".join(cells) + " || chr(10)"
        names = sql.SQL(", ").join(sql.Identifier(column.name) for *_, column in pairs)
        count = 0
        with (
            self.con.cursor() as cursor,
            cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(ROWS, names)) as copy,
        ):
            for part in rows.project(f"{line} AS line").to_arrow_reader(BATCH):
                go_on()
                count += part.num_rows
                copy.write("".join(part.column(0).to_pylist()).encode())
        return count

    def _check_rows(self, columns: list[Column], key: list[Column]) -> None:
        for column in columns:
            if not column.limited:
                continue
            name = sql.Identifier(column.name)
            kept = sql.SQL("{}::{}").format(name, sql.SQL(column.type))
            query = sql.SQL("SELECT count(*), min({}::text) FROM {} WHERE {} IS DISTINCT FROM {}").format(
                name, ROWS, _exact(name, column), _exact(kept, column)
            )
            try:
                wrong, example = self.con.execute(query).fetchone()
            except psycopg.errors.NumericValueOutOfRange:
                raise RemoteError(
                    f"{self.name}: a number in {column.name} is too large for {column.type}."
                ) from None
            except psycopg.Error as error:
                raise RemoteError(self._said(error)) from error
            if wrong:
                raise RemoteError(
                    f"{self.name}: {_rows(wrong)} in {column.name} would be cut or rounded to fit in "
                    f"{column.type}, such as {example[:100]}."
                )
        if not key:
            return
        names = sql.SQL(", ").join(sql.Identifier(column.name) for column in key)
        empty = sql.SQL(" OR ").join(
            sql.SQL("{} IS NULL").format(sql.Identifier(column.name)) for column in key
        )
        shown = ", ".join(column.name for column in key)
        with self._errors():
            count = self.con.execute(sql.SQL("SELECT count(*) FROM {} WHERE {}").format(ROWS, empty))
            if count.fetchone()[0]:
                raise LakeError(f"{shown} is empty in some rows in LakeDojo, so it can't be the key.")
            again = DOUBLE.format(sql.SQL("SELECT FROM {}").format(ROWS), names)
            if self.con.execute(again).fetchone()[0]:
                raise LakeError(
                    f"Several rows of the LakeDojo table have the same {shown}, so it can't be the key. "
                    "Choose columns that are different in every row."
                )

    def _replace(
        self, place: sql.Composable, target: Target, columns: list[Column], count: int
    ) -> dict[str, int]:
        removed = self.con.execute(sql.SQL("DELETE FROM {}").format(place)).rowcount
        added = self._insert(target, columns, sql.SQL(""))
        if added != count:
            raise LakeError(f"A trigger or rule on {target.path} left out some rows, so none were saved.")
        return {"removed": removed}

    def _update(
        self, place: sql.Composable, target: Target, columns: list[Column], key: list[Column]
    ) -> dict[str, int]:
        same_key = sql.SQL(" AND ").join(
            sql.SQL("t.{0} = r.{0}").format(sql.Identifier(column.name)) for column in key
        )
        names = sql.SQL(", ").join(sql.Identifier("r", column.name) for column in key)
        both = sql.SQL("SELECT FROM {} t JOIN {} r ON {}").format(place, ROWS, same_key)
        if self.con.execute(DOUBLE.format(both, names)).fetchone()[0]:
            shown = ", ".join(column.name for column in key)
            raise LakeError(
                f"Several rows of {target.path} have the same {shown}, so LakeDojo can't tell which one to "
                "update. Choose another key."
            )
        changed, others = 0, [column for column in columns if column not in key]
        if others:
            # Rows that are the same stay untouched, so they start no triggers.
            different = sql.SQL(" OR ").join(
                sql.SQL("{} IS DISTINCT FROM {}").format(
                    *(_exact(sql.Identifier(side, column.name), column) for side in "tr")
                )
                for column in others
            )
            values = sql.SQL(", ").join(
                sql.SQL("{0} = r.{0}").format(sql.Identifier(column.name)) for column in others
            )
            update = sql.SQL("UPDATE {} t SET {} FROM {} r WHERE {} AND ({})")
            changed = self.con.execute(update.format(place, values, ROWS, same_key, different)).rowcount
        only_new = sql.SQL(" WHERE NOT EXISTS (SELECT 1 FROM {} t WHERE {})").format(place, same_key)
        return {"new": self._insert(target, columns, only_new), "changed": changed}

    def _insert(self, target: Target, columns: list[Column], where: sql.Composable) -> int:
        names = sql.SQL(", ").join(sql.Identifier(column.name) for column in columns)
        # The words at the end of the first line are only for a column that is GENERATED ALWAYS.
        insert = sql.SQL("INSERT INTO {} ({}) OVERRIDING SYSTEM VALUE SELECT {} FROM {} r{}").format(
            sql.Identifier(target.schema, target.table), names, names, ROWS, where
        )
        return self.con.execute(insert).rowcount

    def _commit(self, target: Target) -> None:
        try:
            with self._errors(target):
                self.con.commit()
        except RemoteError as error:
            if self.con.broken:
                raise Unsure(
                    f"The connection to {self.name} was lost at the very last moment. Either all rows were "
                    f"saved in {target.path} or none. Run it again to be sure."
                ) from error
            raise

    def _said(self, error: Exception, target: Target | None = None) -> str:
        if isinstance(error, psycopg.errors.LockNotAvailable):
            return (
                f"{self.name}: another program is writing in this table, and had not finished after "
                f"{LOCK_SECONDS} seconds. Run it again later."
            )
        said = getattr(error, "diag", None)
        if not said or not said.message_primary:
            return f"{self.name}: {str(error).strip()}"
        parts = [said.message_primary, said.message_detail]
        if (said.context or "").startswith("COPY lakedojo_rows, "):
            parts.append(said.context.removeprefix("COPY lakedojo_rows, ").split("\n")[0])
        if isinstance(error, psycopg.errors.IntegrityError) and target and target.mode == "replace":
            if said.table_name and said.table_name != target.table:
                parts.append("Other tables point to these rows, so update rows by a key instead")
        return f"{self.name}: " + ". ".join(part.strip().rstrip(".") for part in parts if part) + "."

    def _errors(self, target: Target | None = None) -> "_Errors":
        return _Errors(self, target)


class _Errors:
    def __init__(self, writer: Writer, target: Target | None) -> None:
        self.writer, self.target = writer, target

    def __enter__(self) -> None:
        pass

    def __exit__(self, kind, error, trace) -> None:
        if isinstance(error, (psycopg.Error, UnicodeError)):
            raise RemoteError(self.writer._said(error, self.target)) from error


def _rows(count: int) -> str:
    return "1 value" if count == 1 else f"{count:,} values"


def _exact(value: sql.Composable, column: Column) -> sql.Composable:
    """For comparing: also capitals count where the column ignores them, and JSON has no = of its own."""
    if column.kind in TEXTS or column.kind == "json":
        return sql.SQL('({})::text COLLATE "C"').format(value)
    return value


def _cell(name: str, kind: str, column: Column) -> str:
    """The SQL for DuckDB that writes a value as COPY reads it."""
    value, base = quote(name), _base(kind)
    if base in ("VARCHAR", "ENUM", "JSON"):
        written = f"CAST({value} AS VARCHAR)"
        for character, escaped in (("\\", "\\\\"), ("\t", "\\t"), ("\n", "\\n"), ("\r", "\\r")):
            written = f"replace({written}, chr({ord(character)}), {text(escaped)})"
        return written
    if base == "BLOB":
        return f"'\\\\x' || hex({value})"
    if base == "FLOAT" and column.kind == "float8":
        value = f"CAST({value} AS DOUBLE)"
    written = f"CAST({value} AS VARCHAR)"
    return f"replace({written}, ' (BC)', ' BC')" if base.startswith(("DATE", "TIMESTAMP")) else written


def _base(kind: str) -> str:
    """The type of DuckDB without its digits. Lists and other nested types stay as they are."""
    return kind.split("(")[0] if kind.startswith(("DECIMAL(", "ENUM(")) and kind.endswith(")") else kind


def _check_table(name: str, seen: _Table, target: Target) -> None:
    if seen.kind not in ("r", "p"):
        raise LakeError(f"{target.path} in {name} is not a table, so it can't be filled.")
    needed = {"SELECT", "INSERT", "DELETE" if target.mode == "replace" else "UPDATE"}
    if missing := sorted(needed & set(seen.missing)):
        raise LakeError(
            f"{name}: this account lacks the permission {', '.join(missing)} on {target.path}. "
            f"GRANT SELECT, INSERT, UPDATE, DELETE gives it all it needs."
        )
    if seen.policies:
        raise LakeError(
            f"Row level security on {target.path} also counts for this account of {name}, so it can't see "
            "or change every row. Give the account BYPASSRLS. The rules for everyone else stay."
        )
    if target.mode == "replace" and seen.emptied_with_it:
        raise LakeError(
            f"Replacing all rows of {target.path} would also delete or change rows in "
            f"{', '.join(seen.emptied_with_it)}, which point to it. Update rows by a key instead."
        )


def _pair(rows: duckdb.DuckDBPyRelation, seen: _Table, target: Target) -> list[tuple[str, str, Column]]:
    """Each column of the LakeDojo table with its type and the column that it goes to."""
    pairs, problems, left = [], [], {column.name: column for column in seen.columns}
    for name, kind in zip(rows.columns, map(str, rows.types), strict=True):
        close = [one for one in left if one.lower() == name.lower()]
        found = left.pop(name if name in left else close[0] if len(close) == 1 else "", None)
        if not found:
            problems.append(f"{target.path} has no column {name}.")
        elif found.computed:
            problems.append(f"{found.name} is worked out by PostgreSQL itself, so it can't be sent.")
        elif _base(kind) not in FITS.get(found.kind, ()) and not (
            found.kind in ("int2", "int4", "int8") and kind.startswith("DECIMAL(") and kind.endswith(",0)")
        ):
            problems.append(_mismatch(name, kind, found))
        elif found.always and target.mode == "update" and found.name not in target.key:
            problems.append(f"{found.name} is GENERATED ALWAYS, so it can only be the key.")
        else:
            pairs.append((name, kind, found))
    for column in left.values():
        if column.computed or column.filled:
            continue
        if column.required or target.mode == "replace":
            problems.append(f"The LakeDojo table has no column {column.name}, which {target.path} needs.")
    known = {column.name for *_, column in pairs}
    if not problems:
        problems = [f"The key {one} is not in both tables." for one in target.key if one not in known]
    if problems:
        raise LakeError("The columns don't match. " + " ".join(problems))
    return pairs


def _mismatch(name: str, kind: str, column: Column) -> str:
    said = f"{name} is {kind} in LakeDojo and {column.type} there."
    if not column.kind or column.kind not in FITS:
        return f"{said} LakeDojo can't fill that type."
    if column.kind == "numeric" and kind in ("DOUBLE", "FLOAT"):
        digits = column.type.removeprefix("numeric") or "(18,2)"
        return f"{said} That is not exact, so make it CAST({name} AS DECIMAL{digits}) in LakeDojo first."
    if column.kind == "timestamptz" and kind == "TIMESTAMP":
        return f"{said} Say in which time zone it is, such as {name} AT TIME ZONE 'UTC'."
    return f"{said} Convert it in LakeDojo first, with CAST."
