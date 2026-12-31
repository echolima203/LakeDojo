"""Connections to other databases, and who may use them.

A connection reads, or it writes. One that writes is only for sending tables with a job (see sending.py),
into the schemas that an admin listed. Nobody can read with it, and no SQL of a person ever runs on it.

Only admins make and change them. Everyone who may use a connection can read all that its account
in the other database can read, so that account should be read-only and see no more than needed.
"""

import logging
import threading
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Annotated, Literal

import psycopg
import pyarrow as pa
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from .access import Access, people_with_access, save_access
from .api import Admin, Db, SignedIn, User, who
from .catalog import Identifier
from .lake import LakeError, friendly_type
from .outside import OWN_DATABASES
from .postgres_writer import SIGN_IN, Writer, open_writer
from .remote import DATABASES, Remote
from .remote_supabase import INTERNAL
from .runner import as_text
from .statement import Statement
from .workspaces import open_here

router = APIRouter(prefix="/api/connections")
log = logging.getLogger("lakedojo")

PREVIEW_ROWS = 50
SHOWN_TABLES = 5000
"""The page knows this number too, in connected.tsx."""

Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^\x00-\x1f]+$")
]
Secret = Annotated[str, StringConstraints(max_length=10_000, pattern=r"^[^\x00]*$")]


Kind = Literal[
    "postgresql", "supabase", "sqlserver", "mysql", "oracle", "db2", "hana", "databricks", "snowflake",
    "bigquery", "odoo", "s3", "gcs", "azure", "supabase_storage", "gdrive", "sharepoint", "rest",
]  # fmt: skip
Place = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000, pattern=r"^[^\x00-\x1f]*$")]
"""A database, or for files a folder. People can paste the long address of their browser."""


class Settings(BaseModel):
    host: Text
    port: Annotated[int, Field(ge=1, le=65535)]
    database: Place
    username: Text
    encryption: Literal["verified", "required", "none"] = "required"


Schemas = Annotated[list[Text], Field(min_length=1, max_length=100)]


class NewConnection(Settings):
    name: Identifier
    kind: Kind = "postgresql"
    password: Secret
    write_schemas: Schemas | None = None
    """Makes it a connection that writes, only in these schemas. None: it only reads."""


class ConnectionChange(Settings):
    password: Secret | None = None
    """None keeps the one that is saved."""
    write_schemas: Schemas | None = None
    """None keeps them too. A connection that reads can't become one that writes."""


ONLY_WRITES = "{} is only for sending tables with a job. To read there, use a connection that reads."

CONNECTIONS = """
    SELECT c.id, c.name, c.kind, c.host, c.port, c.database, c.username, c.encryption, c.everyone,
        c.write_schemas, o.name AS owner, CASE WHEN %(role)s = 'admin' THEN 'manage' ELSE 'read' END AS access
    FROM connections c
    JOIN users o ON o.id = c.owner_id
    LEFT JOIN connection_access a ON a.connection_id = c.id AND a.user_id = %(user)s
    WHERE (%(role)s = 'admin' OR c.everyone IS NOT NULL OR a.level IS NOT NULL)
        AND connection_open_in(%(workspace)s, c.id)"""
FOR_ADMINS = ("host", "port", "username", "encryption")


def _visible(connection: dict) -> dict:
    if connection["access"] == "manage":
        return connection
    return {key: value for key, value in connection.items() if key not in FOR_ADMINS}


def find_connection(db: psycopg.Connection, user: dict, name: str, lock: str = "") -> dict:
    found = db.execute(f"{CONNECTIONS} AND c.name = %(name)s {lock}", who(user, name=name)).fetchone()
    if not found:
        raise HTTPException(
            404, f"There is no connection called {name[:100]}, or you don't have access to it."
        )
    return found


def open_remote(state, user: dict, name: str) -> Remote:
    """The settings to connect with, if this person may use them."""
    with state.pool.connection() as db:
        found = find_connection(db, user, name)
        if found["write_schemas"]:
            raise HTTPException(422, ONLY_WRITES.format(name))
        locked = db.execute("SELECT password FROM connections WHERE id = %s", [found["id"]]).fetchone()
    return _remote(found, state.vault.unlock(locked["password"]), user["role"] == "admin")


def find_writable(db: psycopg.Connection, user: dict, name: str) -> dict:
    found = find_connection(db, user, name)
    if not found["write_schemas"]:
        raise HTTPException(
            422, f"{name} only reads. To send tables, an admin makes a separate connection that may write."
        )
    return found


def open_writable(state, user: dict, name: str, minutes: float = 1) -> Writer:
    """For sending tables, if this person may use this connection."""
    with state.pool.connection() as db:
        found = find_writable(db, user, name)
        locked = db.execute("SELECT password FROM connections WHERE id = %s", [found["id"]]).fetchone()
    remote = _remote(found, state.vault.unlock(locked["password"]), user["role"] == "admin")
    return open_writer(remote, found["write_schemas"], minutes)


def _remote(settings: dict, password: str, for_admin: bool = True) -> Remote:
    fields = ("name", "kind", "host", "port", "database", "username", "encryption")
    return Remote(password=password, for_admin=for_admin, **{key: settings[key] for key in fields})


def remotes_for(state, user: dict, statement: Statement) -> dict[str, Remote]:
    return {
        name: open_remote(state, user, name)
        for name in {name for name, _ in statement.remote} | {table.connection for table in statement.outside}
    }


def check(remote: Remote, write_schemas: list[str] | None = None) -> None:
    if not remote.database and remote.kind not in ("hana", "odoo", "rest"):
        raise HTTPException(422, "Enter the name of the database, or of what holds the tables or files.")
    if write_schemas:
        _check_schemas(remote.kind, write_schemas)
    try:
        if write_schemas:
            with open_writer(remote, write_schemas) as writer:
                return writer.check()
        with remote.open() as session:
            session.tables()
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


def _check_schemas(kind: str, schemas: list[str]) -> None:
    if kind not in SIGN_IN:
        raise HTTPException(422, "LakeDojo can only write to PostgreSQL and Supabase.")
    for schema in schemas:
        own = schema.startswith("pg_") or schema == "information_schema"
        if own or (kind == "supabase" and schema in INTERNAL):
            raise HTTPException(422, f"The schema {schema} belongs to the database itself.")


@router.get("")
def list_connections(user: User, db: Db):
    rows = db.execute(CONNECTIONS + " ORDER BY c.name", who(user))
    return [_visible(row) for row in rows]


@router.post("", status_code=201)
def create_connection(new: NewConnection, user: Admin, db: Db, request: Request):
    """Saves it only when it works."""
    values = new.model_dump()
    password = values.pop("password")
    if new.name == "lake" or new.name in OWN_DATABASES:
        raise HTTPException(422, "LakeDojo uses this name itself. Choose another one.")
    if db.execute("SELECT id FROM connections WHERE name = %s", [new.name]).fetchone():
        raise HTTPException(409, "This name is already taken. Choose another one.")
    check(_remote(values, password), new.write_schemas)
    try:
        made = db.execute(
            """INSERT INTO connections
                   (name, kind, host, port, database, username, encryption, password, write_schemas,
                    owner_id)
               VALUES (%(name)s, %(kind)s, %(host)s, %(port)s, %(database)s, %(username)s, %(encryption)s,
                   %(locked)s, %(write_schemas)s, %(owner)s) RETURNING id""",
            values | {"locked": request.app.state.vault.lock(password), "owner": user["id"]},
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "This name is already taken. Choose another one.") from None
    open_here(db, "connection", user, made["id"])
    return find_connection(db, user, new.name)


@router.get("/{name}")
def show_connection(name: str, user: User, db: Db):
    return _visible(find_connection(db, user, name))


@router.put("/{name}")
def change_connection(name: str, change: ConnectionChange, user: Admin, db: Db, request: Request):
    old = find_connection(db, user, name, "FOR UPDATE OF c")
    values, vault = change.model_dump(), request.app.state.vault
    password = values.pop("password")
    if values["write_schemas"] and not old["write_schemas"]:
        raise HTTPException(422, "This connection only reads. Make a separate one that may write.")
    values["write_schemas"] = values["write_schemas"] or old["write_schemas"]
    if password is None:
        if any(old[key] != values[key] for key in FOR_ADMINS):
            # Otherwise the saved password could be sent to a server of someone's own.
            raise HTTPException(422, "Enter the password again, because the server or account changed.")
        locked = db.execute("SELECT password FROM connections WHERE id = %s", [old["id"]]).fetchone()
        try:
            password = vault.unlock(locked["password"])
        except LakeError as error:
            raise HTTPException(422, str(error)) from error
    check(_remote(values | {"name": name, "kind": old["kind"]}, password), values["write_schemas"])
    db.execute(
        """UPDATE connections SET host = %(host)s, port = %(port)s, database = %(database)s,
               username = %(username)s, encryption = %(encryption)s, password = %(locked)s,
               write_schemas = %(write_schemas)s
           WHERE id = %(id)s""",
        values | {"locked": vault.lock(password), "id": old["id"]},
    )
    return find_connection(db, user, name)


@router.delete("/{name}", status_code=204)
def delete_connection(name: str, user: Admin, db: Db):
    db.execute("DELETE FROM connections WHERE id = %s", [find_connection(db, user, name)["id"]])


@router.get("/{name}/access")
def show_access(name: str, user: Admin, db: Db):
    connection = find_connection(db, user, name)
    people = people_with_access(db, "connection", connection["id"], user)
    return {"everyone": connection["everyone"], "owner": connection["owner"], "people": people}


@router.put("/{name}/access", status_code=204)
def change_access(name: str, access: Access, user: Admin, db: Db):
    if access.everyone == "write" or any(person.level == "write" for person in access.people):
        raise HTTPException(422, "A connection can only be used to read.")
    connection = find_connection(db, user, name, "FOR UPDATE OF c")
    save_access(db, "connection", connection["id"], access, user)


# What is in the other database


class TableLists:
    """Remembers which tables each connection has, for the search and while people type.

    It doesn't check access. Only ask it for a connection that the person may use.
    """

    SECONDS = 3600

    def __init__(self) -> None:
        self._found: dict[tuple, tuple[float, list[dict]]] = {}
        self._reading: set[tuple] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _key(remote: Remote) -> tuple:
        # With another account or server, the old list no longer counts.
        return (remote.name, remote.kind, remote.host, remote.port, remote.database, remote.username)

    def known(self, remote: Remote) -> list[dict] | None:
        when, tables = self._found.get(self._key(remote), (0.0, []))
        return tables if when and time.monotonic() - when < self.SECONDS else None

    def read(self, remote: Remote) -> list[dict]:
        with remote.open() as session:
            tables = session.tables()
        self._found[self._key(remote)] = (time.monotonic(), tables)
        return tables

    def soon(self, remote: Remote) -> list[dict]:
        """What is known now. When that is nothing or old, it is there for the next time."""
        key = self._key(remote)
        if (found := self.known(remote)) is not None:
            return found
        with self._lock:
            if key in self._reading:
                return []
            self._reading.add(key)
        threading.Thread(target=self._read_soon, args=[remote], daemon=True).start()
        return self._found.get(key, (0.0, []))[1]

    def _read_soon(self, remote: Remote) -> None:
        key = self._key(remote)
        try:
            self.read(remote)
        except Exception as error:
            log.info("Could not list the tables of %s: %s", remote.name, error)
            # Not again for the next five minutes.
            old = self._found.get(key, (0.0, []))[1]
            self._found[key] = (time.monotonic() - self.SECONDS + 300, old)
        finally:
            with self._lock:
                self._reading.discard(key)


def known_tables(state, user: dict, db: psycopg.Connection, words: str = "") -> list[dict]:
    """The tables of all databases that this person may use, as far as LakeDojo knows them now.

    Long lists are cut, and `words` finds the rest.
    """
    found = []
    for row in db.execute(CONNECTIONS + " ORDER BY c.name", who(user)):
        if row["kind"] not in DATABASES or row["write_schemas"]:
            continue
        locked = db.execute("SELECT password FROM connections WHERE id = %s", [row["id"]]).fetchone()
        try:
            remote = _remote(row, state.vault.unlock(locked["password"]))
        except LakeError:
            continue
        found += [
            {"connection": row["name"], "schema": t["schema"], "name": t["name"], "view": t["view"]}
            for t in shorten(with_words(state.table_lists.soon(remote), words, row["name"]))
        ]
    return found


def _reading(name: str, user: SignedIn, request: Request) -> Remote:
    try:
        return open_remote(request.app.state, user, name)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


Reading = Annotated[Remote, Depends(_reading)]


@router.get("/{name}/tables")
def list_tables(remote: Reading, request: Request, known: bool = False, words: str = ""):
    """With `known`, a list of up to an hour old will do.

    A very long list is cut, and `words` finds the rest: they must all be in the name.
    """
    lists: TableLists = request.app.state.table_lists
    found = lists.known(remote) if known or words else None
    try:
        return shorten(with_words(found or lists.read(remote), words))
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


def _writing(name: str, user: SignedIn, request: Request) -> Iterator[Writer]:
    try:
        with open_writable(request.app.state, user, name) as writer:
            yield writer
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


Writing = Annotated[Writer, Depends(_writing)]


@router.get("/{name}/targets")
def list_targets(writer: Writing):
    """The tables that a job can fill."""
    return writer.tables()


@router.get("/{name}/target-columns")
def target_columns(schema: str, table: str, writer: Writing):
    return writer.columns({"schema": schema, "name": table})


def with_words(tables: Iterable[dict], words: str, connection: str = "") -> list[dict]:
    wanted = words.lower().split()
    if not wanted:
        return list(tables)
    return [
        t for t in tables if all(word in f"{connection}.{t['schema']}.{t['name']}".lower() for word in wanted)
    ]


def shorten(tables: list[dict]) -> list[dict]:
    """At most as many as a page can show, with some of every schema."""
    if len(tables) <= SHOWN_TABLES:
        return tables
    schemas = Counter(t["schema"] for t in tables)
    left, share = SHOWN_TABLES, {}
    for at, (schema, count) in enumerate(sorted(schemas.items(), key=lambda one: one[1])):
        share[schema] = min(count, left // (len(schemas) - at))
        left -= share[schema]
    shown = []
    for table in tables:
        if share[table["schema"]]:
            share[table["schema"]] -= 1
            shown.append(table)
    return shown


@router.get("/{name}/columns")
def table_columns(schema: str, table: str, remote: Reading):
    """Which columns could show what is new, and which are the key. Reads no rows."""
    if not remote.is_database:
        raise HTTPException(422, "Only a database can tell this.")
    try:
        with remote.open() as session:
            return session.columns({"schema": schema, "name": table})
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


def _one_of(tables: list[dict], schema: str, name: str) -> dict | None:
    return next((t for t in tables if t["name"] == name and t["schema"] == schema), None)


def _shown(data: pa.Table, request: Request) -> dict:
    with request.app.state.lake.cursor() as con:
        rows = con.from_arrow(data)
        columns = [
            {"name": column, "type": friendly_type(str(kind))}
            for column, kind in zip(rows.columns, rows.types, strict=True)
        ]
        return {"columns": columns, "rows": [list(row) for row in as_text(rows)]}


@router.get("/{name}/try")
def try_path(path: Annotated[str, Field(max_length=10_000)], remote: Reading, request: Request):
    """The first rows at a path of a web API."""
    if remote.kind != "rest":
        raise HTTPException(422, "Only a web API has paths.")
    try:
        with remote.open() as session:
            return _shown(session.first_rows({"sql": path}, PREVIEW_ROWS), request)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/{name}/preview")
def preview_table(schema: str, table: str, remote: Reading, request: Request):
    try:
        with remote.open() as session:
            known = request.app.state.table_lists.known(remote) or []
            found = _one_of(known, schema, table) or _one_of(session.tables(), schema, table)
            if not found:
                raise HTTPException(404, "This table does not exist, or the account can't read it.")
            data = session.first_rows(found, PREVIEW_ROWS)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error
    return _shown(data, request)
