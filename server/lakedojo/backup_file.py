"""A backup: one zip file with everything that is in LakeDojo.

about.json            what is in it, and which version of LakeDojo made it
database/<table>      the rows of a table of LakeDojo's own database, as COPY writes them
tables/<number>       a table of the lakehouse, as Parquet
files/<id>            a stored file
apps/<id>             what an app keeps, as a tar file

Only the current rows of a table are in it, and not its earlier versions.
"""

import base64
import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import psycopg
from cryptography.fernet import Fernet, InvalidToken
from psycopg import sql

from .app_box import AppBox, AppError
from .db import connect_options, known_migrations, run_migrations
from .lake import Lake, LakeError, quote, text
from .vault import Vault

FORMAT = 1
CHUNK = 1024 * 1024
# Everyone signs in again after a restore.
LEFT_OUT = {"sessions", "migrations"}
# What the vault encrypts. Another installation of LakeDojo has another key for it.
LOCKED = {
    "ai_models": ["key"],
    "backup_settings": ["password"],
    "channels": ["address"],
    "connections": ["password"],
    "git_folders": ["token"],
    "mail_settings": ["password"],
    "shifu_settings": ["claude_key", "other_key"],
    "sso": ["client_secret"],
}

Tell = Callable[[str, int, int], None]
"""Hears what is going on: a text, how many are done and how many there are."""


class BackupError(LakeError):
    pass


def _with_password(password: str, salt: bytes) -> Fernet:
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26, dklen=32)
    return Fernet(base64.urlsafe_b64encode(key))


# Making one


def write(path: Path, lake: Lake, vault: Vault, box: AppBox, password: str | None, tell: Tell) -> None:
    with (
        tempfile.TemporaryDirectory(dir=path.parent, prefix=".work-") as work,
        zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive,
    ):
        about = {
            "app": "lakedojo",
            "format": FORMAT,
            "made_at": datetime.now(UTC).isoformat(),
            # Only the same key can open this.
            "vault": vault.lock("lakedojo").decode(),
            "key": None,
        }
        if password:
            salt = os.urandom(16)
            locked = _with_password(password, salt).encrypt(vault.secret.encode())
            about["key"] = {"salt": salt.hex(), "locked": locked.decode()}
        about |= _write_database(archive, tell)
        about["tables"] = _write_tables(archive, lake, about["schemas"], Path(work) / "table", tell)
        about["files"] = _write_files(archive, lake, about["files"], tell)
        about["apps"] = _write_apps(archive, box, about["apps"], tell)
        archive.writestr("about.json", json.dumps(about))


def _own_tables(con: psycopg.Connection) -> dict[str, list[str]]:
    """The tables with the columns that can be written, first the ones that others point to."""
    columns: dict[str, list[str]] = {}
    for table, column in con.execute(
        """SELECT c.table_name, c.column_name FROM information_schema.columns c
           JOIN information_schema.tables t USING (table_schema, table_name)
           WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' AND c.is_generated = 'NEVER'
           ORDER BY c.table_name, c.ordinal_position"""
    ):
        columns.setdefault(table, []).append(column)
    needs: dict[str, set[str]] = {table: set() for table in columns}
    for table, other in con.execute(
        """SELECT a.relname, b.relname FROM pg_constraint k
           JOIN pg_class a ON a.oid = k.conrelid JOIN pg_class b ON b.oid = k.confrelid
           WHERE k.contype = 'f' AND k.connamespace = 'public'::regnamespace AND a.oid <> b.oid"""
    ):
        needs[table].add(other)
    ordered: dict[str, list[str]] = {}
    while needs:
        ready = sorted(table for table, others in needs.items() if others <= ordered.keys())
        if not ready:
            raise BackupError("These tables point to each other: " + ", ".join(sorted(needs)))
        for table in ready:
            ordered[table] = columns[table]
            del needs[table]
    return ordered


def _names(columns: list[str]) -> sql.Composed:
    return sql.SQL(", ").join(map(sql.Identifier, columns))


def _connect() -> psycopg.Connection:
    return psycopg.connect(**connect_options() | {"row_factory": psycopg.rows.tuple_row})


def _write_database(archive: zipfile.ZipFile, tell: Tell) -> dict:
    with _connect() as con:
        # Everything as it was at one moment.
        con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        tables = {name: columns for name, columns in _own_tables(con).items() if name not in LEFT_OUT}
        for number, (table, columns) in enumerate(tables.items()):
            tell("Saving users, notebooks, queries and settings", number, len(tables))
            order = sql.SQL("COPY {} ({}) TO STDOUT").format(sql.Identifier(table), _names(columns))
            with archive.open(f"database/{table}", "w", force_zip64=True) as out, con.cursor() as cursor:
                with cursor.copy(order) as rows:
                    for part in rows:
                        out.write(part)
        return {
            "database": tables,
            "migrations": [row[0] for row in con.execute("SELECT name FROM migrations ORDER BY name")],
            "schemas": [row[0] for row in con.execute("SELECT name FROM schemas ORDER BY name")],
            "files": [str(row[0]) for row in con.execute("SELECT id FROM files ORDER BY id")],
            "apps": [row[0] for row in con.execute("SELECT id FROM items WHERE kind = 'app' ORDER BY id")],
            "people": con.execute("SELECT count(*) FROM users").fetchone()[0],
        }


def _write_tables(archive, lake: Lake, schemas: list[str], work: Path, tell: Tell) -> list[dict]:
    found = [(schema, name) for schema in schemas for name in lake.tables(schema, trash=True)]
    written = []
    for number, (schema, name) in enumerate(found):
        tell(f"Saving the table {schema}.{name}", number, len(found))
        table = f"lake.{quote(schema)}.{quote(name)}"
        try:
            with lake.cursor() as con:
                rows = con.execute(
                    f"COPY (FROM {table}) TO {text(str(work))} (FORMAT parquet, COMPRESSION zstd)"
                ).fetchall()[0][0]
        except duckdb.CatalogException:
            continue  # someone has just deleted it
        archive.write(work, f"tables/{number}", zipfile.ZIP_STORED)
        written.append({"schema": schema, "name": name, "rows": rows, "file": f"tables/{number}"})
    return written


def _write_files(archive, lake: Lake, files: list[str], tell: Tell) -> list[str]:
    written = []
    for number, file in enumerate(files):
        tell("Saving files", number, len(files))
        try:
            parts = lake.read_file(file)
        except lake.s3.exceptions.NoSuchKey:
            continue
        with archive.open(f"files/{file}", "w", force_zip64=True) as out:
            for part in parts:
                out.write(part)
        written.append(file)
    return written


def _write_apps(archive, box: AppBox, apps: list[int], tell: Tell) -> list[int]:
    written = []
    kept = box.about()["kept"] if apps else []
    for number, app in enumerate(app for app in apps if app in kept):
        tell("Saving what apps keep", number, len(apps))
        with archive.open(f"apps/{app}", "w", force_zip64=True) as out:
            for part in box.save(app):
                out.write(part)
        written.append(app)
    return written


# Reading one


def read_about(path: Path) -> dict:
    """What is in it. Raises a BackupError when it isn't a backup, or not a whole one."""
    try:
        with zipfile.ZipFile(path) as archive:
            about = json.loads(archive.read("about.json"))
            if about["app"] != "lakedojo" or about["format"] != FORMAT:
                raise BackupError("This backup was made by another version of LakeDojo.")
            wanted = [f"database/{name}" for name in about["database"]]
            wanted += [table["file"] for table in about["tables"]] + [f"files/{f}" for f in about["files"]]
            wanted += [f"apps/{int(app)}" for app in about.get("apps", [])]
            if not set(wanted) <= set(archive.namelist()):
                raise BackupError("Parts of this backup are missing.")
            for file in about["files"]:
                uuid.UUID(file)
            return about
    except (OSError, zipfile.BadZipFile, KeyError, TypeError, ValueError):
        raise BackupError("This file is not a backup of LakeDojo, or a part of it is missing.") from None


def same_key(about: dict, vault: Vault) -> bool:
    try:
        return vault.unlock(about["vault"].encode()) == "lakedojo"
    except LakeError:
        return False


def its_vault(about: dict, password: str) -> Vault:
    key = about["key"]
    try:
        opened = _with_password(password, bytes.fromhex(key["salt"])).decrypt(key["locked"].encode())
    except InvalidToken:
        raise BackupError("This is not the password of this backup.") from None
    return Vault(opened.decode())


def check(path: Path, tell: Tell) -> dict:
    """Reads all of it, so that a broken one is found before anything changes."""
    about = read_about(path)
    if newer := sorted(set(about["migrations"]) - set(known_migrations())):
        raise BackupError(f"A newer LakeDojo made this backup ({newer[-1]}). Update LakeDojo first.")
    with zipfile.ZipFile(path) as archive:
        parts = archive.infolist()
        for number, part in enumerate(parts):
            tell("Checking the backup", number, len(parts))
            try:
                with archive.open(part) as file:
                    while file.read(CHUNK):
                        pass
            except (zipfile.BadZipFile, OSError, EOFError, zipfile.zlib.error):
                raise BackupError("This backup is damaged, so it can't be used.") from None
    return about


def put_back(path: Path, lake: Lake, vault: Vault, theirs: Vault | None, box: AppBox, tell: Tell) -> None:
    """Replaces everything in LakeDojo. Nobody may use it meanwhile.
    `theirs` is the vault that the backup was made with, when it isn't this one."""
    about = read_about(path)
    with zipfile.ZipFile(path) as archive, _connect() as con:
        # When something goes wrong after this, the database stays as it was.
        _read_database(archive, con, about, tell)
        if theirs:
            _change_key(con, theirs, vault)
        put_back_tables(path, lake, box, tell)


def _read_database(archive, con: psycopg.Connection, about: dict, tell: Tell) -> None:
    con.execute("SET LOCAL lock_timeout = '30s'")
    con.execute("DROP SCHEMA public CASCADE")
    con.execute("CREATE SCHEMA public")
    # First as it was in the LakeDojo that made the backup. Then this one changes what is new.
    run_migrations(con, set(about["migrations"]))
    here = _own_tables(con)
    if any(set(columns) - set(here.get(name, [])) for name, columns in about["database"].items()):
        raise BackupError("This backup doesn't fit the version that it says.")
    everything = sql.SQL(", ").join(map(sql.Identifier, here.keys() - {"migrations"}))
    con.execute(sql.SQL("TRUNCATE {}").format(everything))
    tables = [name for name in here if name in about["database"]]
    for number, table in enumerate(tables):
        tell("Putting back users, notebooks, queries and settings", number, len(tables))
        order = sql.SQL("COPY {} ({}) FROM STDIN").format(
            sql.Identifier(table), _names(about["database"][table])
        )
        with archive.open(f"database/{table}") as file, con.cursor() as cursor, cursor.copy(order) as rows:
            while part := file.read(CHUNK):
                rows.write(part)
    # New rows go on counting after the highest number.
    for table, column in con.execute(
        """SELECT table_name, column_name FROM information_schema.columns
           WHERE table_schema = 'public' AND is_identity = 'YES'"""
    ).fetchall():
        con.execute(
            sql.SQL(
                "SELECT setval(pg_get_serial_sequence({}, {}), coalesce(max({}), 0) + 1, false) FROM {}"
            ).format(sql.Literal(table), sql.Literal(column), sql.Identifier(column), sql.Identifier(table))
        )
    run_migrations(con)


def _change_key(con: psycopg.Connection, theirs: Vault, ours: Vault) -> None:
    for table, columns in LOCKED.items():
        for column in columns:
            place, name = sql.Identifier(table), sql.Identifier(column)
            rows = con.execute(
                sql.SQL("SELECT ctid::text, {} FROM {} WHERE {} IS NOT NULL").format(name, place, name)
            ).fetchall()
            for row, locked in rows:
                with contextlib.suppress(LakeError):
                    con.execute(
                        sql.SQL("UPDATE {} SET {} = %s WHERE ctid = %s::tid").format(place, name),
                        [ours.lock(theirs.unlock(locked)), row],
                    )


def put_back_tables(path: Path, lake: Lake, box: AppBox, tell: Tell) -> None:
    """Makes the tables, files and what apps keep the same as in the backup. Can run again after it failed."""
    about = read_about(path)
    with (
        zipfile.ZipFile(path) as archive,
        tempfile.TemporaryDirectory(dir=path.parent, prefix=".work-") as folder,
    ):
        work = Path(folder) / "part"

        def take(name: str) -> None:
            with archive.open(name) as file, work.open("wb") as out:
                shutil.copyfileobj(file, out, CHUNK)

        kept: dict[str, set[str]] = {schema: set() for schema in about["schemas"]}
        for number, table in enumerate(about["tables"]):
            schema, name = table["schema"], table["name"]
            tell(f"Putting back the table {schema}.{name}", number, len(about["tables"]))
            if schema not in kept:
                raise BackupError("This backup doesn't fit together.")
            kept[schema].add(name)
            lake.create_schema(schema)
            take(table["file"])
            with lake.cursor() as con:
                lake.replace_table(con, schema, name, f"SELECT * FROM read_parquet({text(str(work))})")
        for schema in lake.schemas():
            for name in set(lake.tables(schema, trash=True)) - kept.get(schema, set()):
                lake.drop_table(schema, name)
            if schema not in kept:
                lake.drop_schema(schema)
        for schema in kept:
            lake.create_schema(schema)
        for number, file in enumerate(about["files"]):
            tell("Putting back files", number, len(about["files"]))
            take(f"files/{file}")
            lake.put_file(file, work)
        for file in set(lake.files()) - set(about["files"]):
            lake.delete_file(file)
        _put_back_apps(archive, box, about.get("apps", []), take, work, tell)


def _put_back_apps(archive, box: AppBox, apps: list[int], take, work: Path, tell: Tell) -> None:
    try:
        kept = box.about()["kept"]
    except AppError:
        if apps:
            raise
        return  # It isn't there, and this backup doesn't need it.
    for number, app in enumerate(apps):
        tell("Putting back what apps keep", number, len(apps))
        take(f"apps/{app}")
        with work.open("rb") as file:
            box.put_back(app, work.stat().st_size, file)
    for app in set(kept) - set(apps):
        box.remove(app)
