"""Tables (DuckDB on Iceberg) and files (S3) in LakeDojo's storage.

Nothing here checks who is asking: callers must check access first.
"""

import contextlib
import os
import re
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import boto3
import duckdb
from botocore.config import Config

FILES_BUCKET = "files"
TABLES_BUCKET = "lake"
# The catalog's sign-in lasts an hour, so reconnect well before that.
RECONNECT_SECONDS = 30 * 60
OVERLAP_MINUTES = 10
SAMPLE_ROWS = 100
# People can't give a table a name that starts with a digit.
TRASH = "0trash_"
MAX_CELL = 500
# When to join the files of a table.
MANY_FILES = 30
SMALL_FILE = 32 * 1024**2
GONE_SHARE = 0.2

# The types people can choose for an uploaded column.
TYPES = {
    "text": "VARCHAR",
    "whole number": "BIGINT",
    "decimal number": "DOUBLE",
    "yes/no": "BOOLEAN",
    "date": "DATE",
    "date and time": "TIMESTAMP",
}


class LakeError(Exception):
    """A problem the user can fix. The message is shown to them."""


class TableMissing(LakeError):
    pass


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def friendly_type(sql_type: str) -> str:
    for label, known in TYPES.items():
        if sql_type == known:
            return label
    whole = ("TINYINT", "SMALLINT", "INTEGER", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT")
    # The sum of whole numbers is a HUGEINT.
    if sql_type in (*whole, "HUGEINT", "UHUGEINT"):
        return "whole number"
    if sql_type == "FLOAT" or sql_type.startswith("DECIMAL"):
        return "decimal number"
    if sql_type in ("TIMESTAMP WITH TIME ZONE", "TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMP_NS"):
        return "date and time"
    return sql_type.lower()


def csv_problem(error: duckdb.Error) -> LakeError:
    message = str(error)
    line = re.search(r"CSV Error on Line: (\d+)", message)
    column = re.search(r'Error when converting column "(.*)"\. Could not convert string "(.*)" to', message)
    where = f"Line {line[1]}: " if line else ""
    if column:
        return LakeError(f'{where}"{column[2]}" in column "{column[1]}" does not match the chosen type.')
    if "utf-8" in message.lower() or "unicode" in message.lower():
        return LakeError(f"{where}The file is not in UTF-8. Save it as UTF-8 and upload it again.")
    if line:
        return LakeError(f"{where}This line does not fit the rest of the file. Check its commas and quotes.")
    return LakeError("This file can't be read as a table. Check that it is a CSV file with a header row.")


def file_problem(error: duckdb.Error, reader: str) -> LakeError:
    if reader == "read_csv":
        return csv_problem(error)
    if isinstance(error, duckdb.ConversionException):
        value = re.search(r"[Cc]ould not convert string '(.*)' to", str(error))
        which = f'"{value[1]}"' if value else "A value"
        return LakeError(f"{which} does not match the type that was chosen for its column.")
    if reader == "read_json":
        return LakeError("This file can't be read as a table. A JSON file needs a list of objects.")
    return LakeError("This file can't be read as a table. It may be damaged.")


def _nested(sql_type: str) -> bool:
    return sql_type.endswith("]") or sql_type.startswith(("STRUCT", "MAP", "UNION", "VARIANT"))


class Lake:
    def __init__(self) -> None:
        self.key = os.environ.get("LAKEDOJO_S3_KEY", "lakedojo")
        self.secret = Path(os.environ["LAKEDOJO_S3_SECRET_FILE"]).read_text().strip()
        self.s3_host = os.environ.get("LAKEDOJO_S3_HOST", "localhost:8333")
        self.catalog = os.environ.get("LAKEDOJO_CATALOG_URL", "http://localhost:8181")
        self.s3 = boto3.client(
            "s3",
            endpoint_url=f"http://{self.s3_host}",
            aws_access_key_id=self.key,
            aws_secret_access_key=self.secret,
            region_name="us-east-1",
            config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
        )
        self.add_functions = lambda con: None
        """What people's SQL can call besides DuckDB's own functions."""
        self._lock = threading.Lock()
        self._engines: dict[bool, tuple[duckdb.DuckDBPyConnection, float]] = {}

    def _connect(self) -> duckdb.DuckDBPyConnection:
        config = {"autoinstall_known_extensions": "false"}
        if folder := os.environ.get("LAKEDOJO_DUCKDB_EXTENSIONS"):
            config["extension_directory"] = folder
        con = duckdb.connect(config=config)
        for extension in ("httpfs", "avro", "iceberg"):
            con.execute(f"LOAD {extension}")
        con.execute("SET TimeZone = 'UTC'")
        con.execute(
            f"""CREATE SECRET files (TYPE s3, KEY_ID {text(self.key)}, SECRET {text(self.secret)},
                ENDPOINT {text(self.s3_host)}, URL_STYLE 'path', USE_SSL false)"""
        )
        con.execute(
            f"""CREATE SECRET tables (TYPE iceberg, CLIENT_ID {text(self.key)},
                CLIENT_SECRET {text(self.secret)},
                OAUTH2_SERVER_URI {text(self.catalog + "/v1/oauth/tokens")})"""
        )
        con.execute(
            f"""ATTACH {text("s3://" + TABLES_BUCKET)} AS lake
                (TYPE iceberg, ENDPOINT {text(self.catalog)}, SECRET tables)"""
        )
        return con

    def _restrict(self, con: duckdb.DuckDBPyConnection) -> None:
        """Even SQL that gets past our checks can't reach local files, other sites or settings."""
        allowed = ", ".join(text(place) for place in (f"s3://{TABLES_BUCKET}/", f"{self.catalog}/"))
        memory = os.environ.get("LAKEDOJO_QUERY_MEMORY", "50%")
        self.add_functions(con)
        con.execute("SET autoload_known_extensions = false")
        con.execute(f"SET memory_limit = {text(memory)}")
        con.execute(f"SET temp_directory = {text(str(Path(tempfile.gettempdir()) / 'lakedojo-queries'))}")
        con.execute(f"SET allowed_directories = [{allowed}]")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")

    def cursor(self, for_user_sql: bool = False) -> duckdb.DuckDBPyConnection:
        """A connection for one request. Work in progress keeps an old one alive."""
        with self._lock:
            con, opened = self._engines.get(for_user_sql, (None, 0.0))
            if con is None or time.monotonic() - opened > RECONNECT_SECONDS:
                con = self._connect()
                if for_user_sql:
                    self._restrict(con)
                self._engines[for_user_sql] = (con, time.monotonic())
            return con.cursor()

    # Schemas and tables

    def create_schema(self, schema: str) -> None:
        self.cursor().execute(f"CREATE SCHEMA IF NOT EXISTS lake.{quote(schema)}")

    def drop_schema(self, schema: str) -> None:
        self.cursor().execute(f"DROP SCHEMA IF EXISTS lake.{quote(schema)}")

    def schemas(self) -> list[str]:
        found = self.cursor().execute(
            "SELECT schema_name FROM information_schema.schemata WHERE catalog_name = 'lake'"
        )
        return sorted(row[0] for row in found.fetchall())

    def tables(self, schema: str, trash: bool = False) -> list[str]:
        """With `trash`, also those that are in the trash. See trash.py."""
        found = self.cursor().execute(f"SHOW TABLES FROM lake.{quote(schema)}").fetchall()
        return sorted(row[0] for row in found if trash or not row[0].startswith(TRASH))

    def rename_table(self, schema: str, name: str, new: str) -> None:
        self.cursor().execute(f"ALTER TABLE lake.{quote(schema)}.{quote(name)} RENAME TO {quote(new)}")

    def engine_columns(self, schema: str, name: str) -> list[tuple[str, str]]:
        """With the types as DuckDB calls them."""
        try:
            found = self.cursor().execute(f"DESCRIBE lake.{quote(schema)}.{quote(name)}").fetchall()
        except duckdb.CatalogException:
            return []  # someone has just deleted it
        return [row[:2] for row in found]

    def columns(self, schema: str, name: str) -> list[dict]:
        found = self.cursor().execute(f"DESCRIBE lake.{quote(schema)}.{quote(name)}").fetchall()
        return [{"name": row[0], "type": friendly_type(row[1])} for row in found]

    def table(self, schema: str, name: str) -> dict:
        if name not in self.tables(schema):
            raise TableMissing("This table does not exist.")
        con, target = self.cursor(), f"lake.{quote(schema)}.{quote(name)}"
        columns = self.columns(schema, name)
        return {
            "columns": columns,
            "row_count": con.execute(f"SELECT count(*) FROM {target}").fetchone()[0],
            "rows": self._sample(con, f"SELECT * FROM {target}", columns, SAMPLE_ROWS),
        }

    def replace_table(self, con: duckdb.DuckDBPyConnection, schema: str, name: str, select: str) -> int:
        """Makes the table hold this result, also when it doesn't exist yet. Returns the number of rows.

        Whoever reads the table meanwhile sees all of the old rows or all of the new ones.
        """
        target = f"lake.{quote(schema)}.{quote(name)}"
        # First somewhere else: the SELECT may read this same table, and it may fail.
        con.execute(f"CREATE OR REPLACE TEMP TABLE new_rows AS\n{select}")
        try:
            rows = con.execute("SELECT count(*) FROM new_rows").fetchone()[0]
            shape = "SELECT column_name, column_type FROM (DESCRIBE {})"
            if name not in self.tables(schema):
                con.execute(f"CREATE TABLE {target} AS FROM new_rows")
            elif (
                con.execute(shape.format(target)).fetchall()
                == con.execute(shape.format("new_rows")).fetchall()
            ):
                con.execute("BEGIN")
                try:
                    con.execute(f"DELETE FROM {target}")
                    con.execute(f"INSERT INTO {target} FROM new_rows")
                    con.execute("COMMIT")
                except duckdb.Error:
                    with contextlib.suppress(duckdb.Error):
                        con.execute("ROLLBACK")
                    raise
            else:
                try:
                    self._change_columns(con, target)
                except duckdb.TransactionException:
                    raise
                except duckdb.Error:
                    # A kind of column that can't be added, so it has to be another table.
                    beside = f"lake.{quote(schema)}.{quote(name[:58] + '__new')}"
                    con.execute(f"DROP TABLE IF EXISTS {beside}")
                    con.execute(f"CREATE TABLE {beside} AS FROM new_rows")
                    con.execute(f"DROP TABLE {target}")
                    con.execute(f"ALTER TABLE {beside} RENAME TO {quote(name)}")
            return rows
        finally:
            con.execute("DROP TABLE IF EXISTS temp.new_rows")

    @staticmethod
    def _change_columns(con: duckdb.DuckDBPyConnection, target: str) -> None:
        """Gives the table the columns and the rows of new_rows. It stays the same table, so its
        earlier versions stay too."""
        old = [row[0] for row in con.execute(f"DESCRIBE {target}").fetchall()]
        new = [row[:2] for row in con.execute("DESCRIBE new_rows").fetchall()]
        con.execute("BEGIN")
        try:
            con.execute(f"DELETE FROM {target}")
            # In between, because a table can't be without columns.
            for number, (_, kind) in enumerate(new):
                con.execute(f"ALTER TABLE {target} ADD COLUMN {quote(f'__new_{number}')} {kind}")
            for column in old:
                con.execute(f"ALTER TABLE {target} DROP COLUMN {quote(column)}")
            for number, (column, _) in enumerate(new):
                con.execute(
                    f"ALTER TABLE {target} RENAME COLUMN {quote(f'__new_{number}')} TO {quote(column)}"
                )
            con.execute(f"INSERT INTO {target} FROM new_rows")
            con.execute("COMMIT")
        except duckdb.Error:
            with contextlib.suppress(duckdb.Error):
                con.execute("ROLLBACK")
            raise

    def newest(self, con: duckdb.DuckDBPyConnection, schema: str, name: str, column: str) -> tuple | None:
        """The column with its right name, and the value from which on rows can be new. None says that
        everything is new."""
        found = {c["name"].lower(): c for c in self.columns(schema, name)}.get(column.lower())
        if not found:
            raise LakeError(f"There is no column {column} in {schema}.{name}, so NEW ROWS BY can't use it.")
        highest, kind = f"max({quote(found['name'])})", found["type"]
        # A moment is given out before the row is saved, so a little later an older one can still
        # appear. And one mistake far in the future must not hide everything that comes before it.
        if kind == "date and time":
            highest = (
                f"""least({highest}, now()::TIMESTAMP + INTERVAL 1 DAY) - INTERVAL {OVERLAP_MINUTES} MINUTE"""
            )
        elif kind == "date":
            highest = f"least({highest}, current_date + 1)"
        elif "number" not in kind:
            raise LakeError(f"NEW ROWS BY needs a column with a time or a number. {found['name']} is {kind}.")
        value = con.execute(f"SELECT {highest} FROM lake.{quote(schema)}.{quote(name)}").fetchall()[0][0]
        return None if value is None else (found["name"], value)

    def merge_rows(
        self, con: duckdb.DuckDBPyConnection, schema: str, name: str, rows: str, new_by: str, key: list[str]
    ) -> int:
        """Adds these rows, in the place of the ones with the same key. Returns how many were new or
        different. Whoever reads the table meanwhile sees the old rows or the new ones."""
        target = f"lake.{quote(schema)}.{quote(name)}"
        given = [row[0] for row in con.execute(f"DESCRIBE {rows}").fetchall()]
        for column in [new_by, *key]:
            if column.lower() not in [one.lower() for one in given]:
                raise LakeError(f"The query gives no column {column}.")
        keys = ", ".join(map(quote, key))
        empty = " OR ".join(f"{quote(column)} IS NULL" for column in key)
        if con.execute(f"SELECT count(*) FROM {rows} WHERE {empty}").fetchall()[0][0]:
            raise LakeError(f"{', '.join(key)} is empty in some rows, so it can't be the KEY.")
        if con.execute(f"SELECT 1 FROM {rows} GROUP BY {keys} HAVING count(*) > 1 LIMIT 1").fetchall():
            raise LakeError(
                f"Several rows have the same {', '.join(key)}, so it can't be the KEY. "
                "Choose columns that are different in every row."
            )
        if name not in self.tables(schema):
            return con.execute(f"CREATE TABLE {target} AS FROM {rows}").fetchall()[0][0]
        there = [column["name"] for column in self.columns(schema, name)]
        if {one.lower() for one in there} != {one.lower() for one in given}:
            raise LakeError(
                f"The columns of the source are no longer the same as in {schema}.{name}. "
                "Delete that table and run this again, to copy everything once."
            )
        try:
            con.execute(f"CREATE OR REPLACE TEMP TABLE new_rows AS FROM {target} LIMIT 0")
            con.execute(f"INSERT INTO new_rows BY NAME FROM {rows}")
            con.execute(
                f"""CREATE OR REPLACE TEMP TABLE changed_rows AS FROM new_rows
                    EXCEPT (FROM {target} SEMI JOIN new_rows USING ({keys}))"""
            )
            count = con.execute("SELECT count(*) FROM changed_rows").fetchall()[0][0]
            if count:
                con.execute("BEGIN")
                try:
                    con.execute(f"DELETE FROM {target} WHERE ({keys}) IN (SELECT ({keys}) FROM changed_rows)")
                    con.execute(f"INSERT INTO {target} FROM changed_rows")
                    con.execute("COMMIT")
                except duckdb.Error:
                    with contextlib.suppress(duckdb.Error):
                        con.execute("ROLLBACK")
                    raise
            return count
        finally:
            con.execute("DROP TABLE IF EXISTS temp.new_rows")
            con.execute("DROP TABLE IF EXISTS temp.changed_rows")

    def version(self, schema: str, name: str) -> str:
        """Every change makes another one. Empty for a table that never had a row."""
        table = f"lake.{quote(schema)}.{quote(name)}"
        # Joining files is a "replace". It changes no rows.
        found = self.cursor().execute(
            f"""SELECT snapshot_id FROM iceberg_snapshots({table})
                ORDER BY operation = 'replace', sequence_number DESC LIMIT 1"""
        )
        return str((found.fetchone() or [""])[0])

    def versions(self, schema: str, name: str) -> list[dict]:
        """All that are left, with the oldest first."""
        found = self.cursor().execute(
            f"""SELECT snapshot_id, timestamp_ms, operation,
                    TRY_CAST(summary['total-records'] AS BIGINT)
                        - coalesce(TRY_CAST(summary['total-position-deletes'] AS BIGINT), 0)
                FROM iceberg_snapshots(lake.{quote(schema)}.{quote(name)}) ORDER BY sequence_number"""
        )
        actions = {"append": "insert", "overwrite": "update", "delete": "delete", "replace": "tidy"}
        return [
            {
                "id": str(version),
                "at": at.replace(tzinfo=UTC),
                "action": actions.get(kind, "update"),
                "rows": rows,
            }
            for version, at, kind, rows in found.fetchall()
        ]

    def rows_of_version(self, schema: str, name: str, version: str) -> dict:
        con = self.cursor()
        old = f"SELECT * FROM lake.{quote(schema)}.{quote(name)} AT (VERSION => {int(version)})"
        columns = [
            {"name": row[0], "type": friendly_type(row[1])}
            for row in con.execute(f"DESCRIBE {old}").fetchall()
        ]
        return {
            "columns": columns,
            "row_count": con.execute(f"SELECT count(*) FROM ({old})").fetchone()[0],
            "sample": self._sample(con, old, columns, SAMPLE_ROWS),
        }

    def join_files(self, schema: str, name: str) -> bool:
        """Every change adds files, also with the rows that no longer count, and each query reads all
        of them. This writes the rows of now in as few files as possible, when that helps."""
        con, table = self.cursor(), f"lake.{quote(schema)}.{quote(name)}"
        newest = con.execute(
            f"""SELECT operation, TRY_CAST(summary['total-records'] AS BIGINT),
                    TRY_CAST(summary['total-position-deletes'] AS BIGINT),
                    TRY_CAST(summary['total-data-files'] AS BIGINT),
                    TRY_CAST(summary['total-files-size'] AS BIGINT)
                FROM iceberg_snapshots({table}) ORDER BY sequence_number DESC LIMIT 1"""
        ).fetchone()
        if not newest or newest[0] == "replace":
            return False
        rows, gone, files, size = (value or 0 for value in newest[1:])
        small = files > MANY_FILES and size / files < SMALL_FILE
        if not small and gone <= rows * GONE_SHARE:
            return False
        con.execute(f"CALL iceberg_rewrite_data_files({table}, rewrite_all => true)").fetchall()
        return True

    def forget_versions(self, schema: str, name: str, before: datetime, left_behind: datetime) -> None:
        """Deletes the versions from before that moment, but never the newest one, and then the files
        that no version uses and that are older than `left_behind`."""
        con, table = self.cursor(), f"lake.{quote(schema)}.{quote(name)}"
        con.execute(
            f"""CALL iceberg_expire_snapshots({table}, retain_last => 1,
                older_than => TIMESTAMP {text(f"{before:%Y-%m-%d %H:%M:%S.%f}")})"""
        ).fetchall()
        versions = con.execute(
            f"SELECT snapshot_id, manifest_list FROM iceberg_snapshots({table})"
        ).fetchall()
        if not versions:
            return
        used = set()
        for version, _ in versions:
            files = f"SELECT file_path FROM iceberg_metadata({table}, snapshot_from_id => {version}::UBIGINT)"
            files += " WHERE status <> 'DELETED'"
            used.update(row[0] for row in con.execute(files).fetchall())
        folder = versions[0][1].rsplit("/metadata/", 1)[0].removeprefix(f"s3://{TABLES_BUCKET}/") + "/data/"
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=TABLES_BUCKET, Prefix=folder)
        # First the whole list, because what is found must not change while it is read.
        files = [entry for page in pages for entry in page.get("Contents", [])]
        for file in files:
            if f"s3://{TABLES_BUCKET}/{file['Key']}" not in used and file["LastModified"] < left_behind:
                self.s3.delete_object(Bucket=TABLES_BUCKET, Key=file["Key"])

    def go_back(self, schema: str, name: str, version: str) -> None:
        """Gives the table the rows of an earlier version again. That makes a new version."""
        table = f"lake.{quote(schema)}.{quote(name)}"
        rows = f"AT (VERSION => {int(version)})" if version else "LIMIT 0"
        self.replace_table(self.cursor(), schema, name, f"SELECT * FROM {table} {rows}")

    def drop_table(self, schema: str, name: str) -> None:
        if name not in self.tables(schema, trash=True):
            raise TableMissing("This table does not exist.")
        self.cursor().execute(f"DROP TABLE lake.{quote(schema)}.{quote(name)}")

    @staticmethod
    def _sample(con, query: str, columns: list[dict], limit: int) -> list[list[str | None]]:
        # As text, because JavaScript would round large numbers.
        cells = ", ".join(f"left(CAST({quote(c['name'])} AS VARCHAR), {MAX_CELL})" for c in columns)
        return [list(row) for row in con.execute(f"SELECT {cells} FROM ({query}) LIMIT {limit}").fetchall()]

    # Files that become a table. `reader` and `file` come from table_files.relation.

    def preview_file(self, reader: str, file: str) -> dict:
        """Guess the columns from the whole file, so late surprises show up now."""
        con = self.cursor()
        source = f"{reader}({self._whole(reader, file)})"
        try:
            found = con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()
            columns = [
                {"name": row[0], "type": label if (label := friendly_type(row[1])) in TYPES else "text"}
                for row in found
            ]
            select = ", ".join(self._plain(row[0], row[1]) for row in found)
            return {
                "columns": columns,
                "rows": self._sample(con, f"SELECT {select} FROM {source}", columns, 20),
            }
        except duckdb.Error as error:
            raise file_problem(error, reader) from error

    def table_from_file(self, reader: str, file: str, schema: str, name: str, columns: list[dict]) -> int:
        """Columns are in file order: {"name": new name, "type": a key of TYPES}."""
        con, options = self.cursor(), self._whole(reader, file)
        try:
            found = con.execute(f"DESCRIBE SELECT * FROM {reader}({options})").fetchall()
            if len(found) != len(columns):
                raise LakeError("The columns do not match the file. Upload it again.")
            wanted = [TYPES[column["type"]] for column in columns]
            # Read a column differently only if its type was changed, so guessed date formats still work.
            changed = {
                old[0]: new
                for old, new in zip(found, wanted, strict=True)
                if friendly_type(old[1]) != friendly_type(new)
            }
            if changed and reader == "read_csv":
                types = ", ".join(f"{text(column)}: {text(new)}" for column, new in changed.items())
                options += f", types = {{{types}}}"
            select = ", ".join(
                f"CAST({self._plain(*old[:2], named=False)} AS {new}) AS {quote(column['name'])}"
                for old, new, column in zip(found, wanted, columns, strict=True)
            )
            result = con.execute(
                f"CREATE TABLE lake.{quote(schema)}.{quote(name)} AS SELECT {select} FROM {reader}({options})"
            )
            return result.fetchone()[0]
        except duckdb.CatalogException as error:
            if "already exists" in str(error):
                raise LakeError(f"There is already a table called {name} in this schema.") from error
            raise
        except (duckdb.ConversionException, duckdb.InvalidInputException) as error:
            raise file_problem(error, reader) from error

    @staticmethod
    def _whole(reader: str, file: str) -> str:
        return file if reader == "read_parquet" else f"{file}, sample_size = -1"

    @staticmethod
    def _plain(name: str, sql_type: str, named: bool = True) -> str:
        """Lists and objects become JSON text, which queries can take apart again."""
        if not _nested(sql_type):
            return quote(name)
        return f"CAST(to_json({quote(name)}) AS VARCHAR)" + (f" AS {quote(name)}" if named else "")

    def table_from_sample(self, path: Path, schema: str, name: str, select: str, na: str) -> int:
        """Only for the samples that come with LakeDojo, because it runs their SQL as it is."""
        try:
            result = self.cursor().execute(
                f"""CREATE TABLE lake.{quote(schema)}.{quote(name)} AS
                    WITH file AS (FROM read_csv({text(str(path))}, sample_size = -1, nullstr = {text(na)}))
                    {select}"""
            )
            return result.fetchone()[0]
        except duckdb.CatalogException as error:
            if "already exists" in str(error):
                raise LakeError(f"There is already a table called {name} in this schema.") from error
            raise

    # Files

    def put_file(self, key: str, path: Path) -> None:
        self.s3.upload_file(str(path), FILES_BUCKET, key)

    def read_file(self, key: str):
        return self.s3.get_object(Bucket=FILES_BUCKET, Key=key)["Body"].iter_chunks(256 * 1024)

    def files(self) -> list[str]:
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=FILES_BUCKET)
        return [entry["Key"] for page in pages for entry in page.get("Contents", [])]

    def delete_file(self, key: str) -> None:
        self.s3.delete_object(Bucket=FILES_BUCKET, Key=key)
