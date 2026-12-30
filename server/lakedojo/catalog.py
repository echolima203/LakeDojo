"""Schemas, tables and files, and who may use them.

Every schema has an owner. The owner and admins decide who else can read or write.
Viewers can never write. People without access are told the schema does not exist.
"""

import uuid
from typing import Annotated, Literal
from urllib.parse import quote as url_quote

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, StringConstraints

from .access import LEVELS, Access, Level, people_with_access, save_access
from .api import Db, SignedIn, User, require, who
from .lake import TYPES, Lake, LakeError, TableMissing
from .table_files import kind_of, relation, sheets_of
from .views import find_view, names_in, refuse_taken, text_for
from .who_changed import noted
from .workspaces import open_here

router = APIRouter(prefix="/api")

# Lowercase names behave the same in DuckDB, Spark and the table catalog.
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
ColumnName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
FileName = Annotated[str, Query(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f\x7f]+$")]

Editor = Annotated[dict, Depends(require("editor"))]


class NewSchema(BaseModel):
    name: Identifier
    description: Description = ""
    everyone: Level | None = None


class DescriptionChange(BaseModel):
    description: Description


class Column(BaseModel):
    name: ColumnName
    type: Literal[tuple(TYPES)]


class NewTable(BaseModel):
    upload_id: str
    name: Identifier
    description: Description = ""
    columns: list[Column]
    sheet: str | None = None
    """Of a workbook. Left out for the first one."""


def get_lake(request: Request) -> Lake:
    return request.app.state.lake


Storage = Annotated[Lake, Depends(get_lake)]

# Names that mean something else in a query.
RESERVED = {"lake", "main", "memory", "temp", "system", "information_schema", "pg_catalog"}

SCHEMAS = """
    SELECT s.id, s.name, s.description, s.everyone, o.name AS owner,
        CASE
            WHEN %(role)s = 'admin' OR (s.owner_id = %(user)s AND %(role)s = 'editor') THEN 'manage'
            WHEN %(role)s = 'editor' AND 'write' IN (s.everyone, a.level) THEN 'write'
            WHEN s.owner_id = %(user)s OR s.everyone IS NOT NULL OR a.level IS NOT NULL THEN 'read'
        END AS access
    FROM schemas s
    JOIN users o ON o.id = s.owner_id
    LEFT JOIN schema_access a ON a.schema_id = s.id AND a.user_id = %(user)s
    WHERE schema_open_in(%(workspace)s, s.id)"""
# A schema that is closed in the workspace is not there for anyone, whatever their rights on it.


def visible_schemas(db: psycopg.Connection, user: dict) -> list[dict]:
    rows = db.execute(SCHEMAS + " ORDER BY s.name", who(user))
    return [row for row in rows if row["access"]]


def find_schema(db: psycopg.Connection, user: dict, name: str, level: str, lock: str = "") -> dict:
    schema = db.execute(f"{SCHEMAS} AND s.name = %(name)s {lock}", who(user, name=name)).fetchone()
    if not schema or not schema["access"]:
        raise HTTPException(404, "This schema does not exist, or you don't have access to it.")
    if LEVELS[schema["access"]] < LEVELS[level]:
        raise HTTPException(403, f"You don't have the right to {level} in this schema.")
    return schema


# Stops a schema from being deleted while something is being added to it.
ADDING = "FOR SHARE OF s"
DELETING = "FOR UPDATE OF s"


@router.get("/schemas")
def list_schemas(user: User, db: Db):
    return visible_schemas(db, user)


@router.post("/schemas", status_code=201)
def create_schema(new: NewSchema, user: Editor, db: Db, lake: Storage):
    if new.name in RESERVED:
        raise HTTPException(422, "This name is used by the system. Choose another one.")
    try:
        made = db.execute(
            """INSERT INTO schemas (name, description, owner_id, everyone) VALUES (%s, %s, %s, %s)
               RETURNING id""",
            [new.name, new.description, user["id"], new.everyone],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        # Also when it is a schema that is closed here. Its name says little, and a second one can't be.
        raise HTTPException(409, "This name is already taken. Choose another one.") from None
    open_here(db, "schema", user, made["id"])
    lake.create_schema(new.name)
    return find_schema(db, user, new.name, "read")


@router.get("/schemas/{name}")
def show_schema(name: str, user: User, db: Db, lake: Storage):
    schema = find_schema(db, user, name, "read")
    notes = {
        row["table_name"]: row["description"]
        for row in db.execute(
            "SELECT table_name, description FROM table_notes WHERE schema_id = %s", [schema["id"]]
        )
    }
    files = db.execute(
        """SELECT f.id, f.name, size, u.name AS uploaded_by, uploaded_at
           FROM files f JOIN users u ON u.id = uploaded_by WHERE schema_id = %s ORDER BY lower(f.name)""",
        [schema["id"]],
    ).fetchall()
    tables = [{"name": table, "description": notes.get(table, "")} for table in lake.tables(name)]
    tables += [
        {"name": view, "description": notes.get(view, ""), "view": True}
        for view in names_in(db, [name]).get(name, [])
    ]
    tables.sort(key=lambda table: table["name"])
    return {**schema, "tables": tables, "files": files}


@router.patch("/schemas/{name}", status_code=204)
def describe_schema(name: str, change: DescriptionChange, user: User, db: Db):
    schema = find_schema(db, user, name, "manage")
    db.execute("UPDATE schemas SET description = %s WHERE id = %s", [change.description, schema["id"]])


@router.delete("/schemas/{name}", status_code=204)
def delete_schema(name: str, user: User, db: Db, lake: Storage):
    schema = find_schema(db, user, name, "manage", DELETING)
    files = db.execute("SELECT FROM files WHERE schema_id = %s LIMIT 1", [schema["id"]]).fetchone()
    if files is not None or names_in(db, [name]) or lake.tables(name):
        raise HTTPException(409, "Delete the tables, views and files in this schema first.")
    if (
        db.execute("SELECT FROM table_trash WHERE schema_id = %s LIMIT 1", [schema["id"]]).fetchone()
        is not None
    ):
        raise HTTPException(
            409, "Tables of this schema are still in the trash. Put them back, or delete them there for good."
        )
    db.execute("DELETE FROM schemas WHERE id = %s", [schema["id"]])
    lake.drop_schema(name)


@router.get("/people")
def list_people(user: Editor, db: Db):
    """Names to choose from when giving access: the people of this workspace."""
    return db.execute(
        """SELECT id, name, email, role_in(%(workspace)s, id) AS role FROM users
           WHERE role_in(%(workspace)s, id) IS NOT NULL ORDER BY lower(name)""",
        who(user),
    ).fetchall()


@router.get("/schemas/{name}/access")
def show_access(name: str, user: User, db: Db):
    schema = find_schema(db, user, name, "manage")
    people = people_with_access(db, "schema", schema["id"], user)
    return {"everyone": schema["everyone"], "owner": schema["owner"], "people": people}


@router.put("/schemas/{name}/access", status_code=204)
def change_access(name: str, access: Access, user: User, db: Db):
    schema = find_schema(db, user, name, "manage", DELETING)
    save_access(db, "schema", schema["id"], access, user)


# Tables


@router.post("/uploads", status_code=201)
async def upload_table(request: Request, user: Editor, name: FileName = "table.csv"):
    """Receive a file and show how it would look as a table."""
    uploads, lake = request.app.state.uploads, request.app.state.lake
    path = await uploads.receive(request)

    def read() -> dict:
        kind = kind_of(path, name)
        sheets = sheets_of(path) if kind == "excel" else []
        with relation(path, kind) as source:
            preview = lake.preview_file(*source)
        return {"upload_id": uploads.keep(path, user["id"], kind), "sheets": sheets, **preview}

    try:
        preview = await run_in_threadpool(read)
    except LakeError as error:
        path.unlink(missing_ok=True)
        raise HTTPException(422, str(error)) from error
    return {"types": list(TYPES), **preview}


@router.get("/uploads/{upload_id}")
def show_sheet(upload_id: str, sheet: str, user: Editor, lake: Storage, request: Request):
    """Another sheet of the same workbook."""
    path, kind = request.app.state.uploads.find(upload_id, user["id"])
    try:
        with relation(path, kind, sheet) as source:
            return lake.preview_file(*source)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/schemas/{name}/tables", status_code=201)
def create_table(name: str, new: NewTable, user: User, db: Db, lake: Storage, request: Request):
    schema = find_schema(db, user, name, "write", ADDING)
    names = [column.name.lower() for column in new.columns]
    if repeated := next((n for n in names if names.count(n) > 1), None):
        raise HTTPException(422, f'Two columns are called "{repeated}". Give one of them another name.')
    uploads = request.app.state.uploads
    path, kind = uploads.find(new.upload_id, user["id"])
    columns = [column.model_dump() for column in new.columns]
    try:
        refuse_taken(db, name, new.name)
        with (
            relation(path, kind, new.sheet) as source,
            noted(request.app.state, user, name, new.name, "upload"),
        ):
            rows = lake.table_from_file(*source, name, new.name, columns)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error
    save_note(db, schema["id"], new.name, new.description)
    uploads.drop(new.upload_id)
    return {"name": new.name, "row_count": rows}


def save_note(db: psycopg.Connection, schema_id: int, table: str, description: str) -> None:
    db.execute(
        """INSERT INTO table_notes VALUES (%s, %s, %s)
           ON CONFLICT (schema_id, table_name) DO UPDATE SET description = excluded.description""",
        [schema_id, table, description],
    )


@router.get("/schemas/{name}/tables/{table}")
def show_table(name: str, table: str, user: User, db: Db, lake: Storage, request: Request):
    schema = find_schema(db, user, name, "read")
    if view := find_view(db, name, table):
        # Its rows have a request of their own, because it can take a while to work them out.
        found = {
            "columns": [{"name": one["name"], "type": one["type"]} for one in view["columns"]],
            "row_count": None,
            "rows": [],
            "view": {key: view[key] for key in ("names", "maker", "changed_at")}
            | {"sql": text_for(request.app.state, user, view)},
        }
    else:
        try:
            found = lake.table(name, table)
        except TableMissing as error:
            raise HTTPException(404, str(error)) from error
    note = db.execute(
        "SELECT description FROM table_notes WHERE schema_id = %s AND table_name = %s", [schema["id"], table]
    ).fetchone()
    return {
        "name": table,
        "description": note["description"] if note else "",
        "access": schema["access"],
        **found,
    }


@router.patch("/schemas/{name}/tables/{table}", status_code=204)
def describe_table(name: str, table: str, change: DescriptionChange, user: User, db: Db, lake: Storage):
    schema = find_schema(db, user, name, "write")
    if not find_view(db, name, table) and table not in lake.tables(name):
        raise HTTPException(404, "This table does not exist.")
    save_note(db, schema["id"], table, change.description)


@router.delete("/schemas/{name}/tables/{table}", status_code=204)
def delete_table(name: str, table: str, user: SignedIn, request: Request):
    """Into the trash."""
    from .trash import throw_away  # it needs this file first

    with request.app.state.pool.connection() as db:
        find_schema(db, user, name, "write")
    try:
        throw_away(request.app.state, user, name, table)
    except LakeError as error:
        raise HTTPException(404, str(error)) from error


# Files


@router.post("/schemas/{name}/files", status_code=201)
async def upload_file(name: str, filename: FileName, request: Request, user: Editor):
    state = request.app.state

    def check() -> None:
        with state.pool.connection() as db:
            find_schema(db, user, name, "write")

    def store(path) -> dict:
        file_id = uuid.uuid4()
        # Upload first: an unlisted file is harmless, a listed file that is missing is not.
        state.lake.put_file(str(file_id), path)
        try:
            with state.pool.connection() as db:
                schema = find_schema(db, user, name, "write", ADDING)
                db.execute(
                    "INSERT INTO files (id, schema_id, name, size, uploaded_by) VALUES (%s, %s, %s, %s, %s)",
                    [file_id, schema["id"], filename, path.stat().st_size, user["id"]],
                )
        except BaseException as error:
            state.lake.delete_file(str(file_id))
            if isinstance(error, psycopg.errors.UniqueViolation):
                raise HTTPException(409, f"There is already a file called {filename}.") from None
            raise
        return {"id": file_id, "name": filename}

    await run_in_threadpool(check)
    path = await state.uploads.receive(request)
    try:
        return await run_in_threadpool(store, path)
    finally:
        path.unlink(missing_ok=True)


def find_file(db: psycopg.Connection, schema: dict, file_id: uuid.UUID) -> dict:
    file = db.execute(
        "SELECT id, name, size FROM files WHERE id = %s AND schema_id = %s", [file_id, schema["id"]]
    ).fetchone()
    if not file:
        raise HTTPException(404, "This file does not exist.")
    return file


@router.get("/schemas/{name}/files/{file_id}")
def download_file(name: str, file_id: uuid.UUID, user: User, db: Db, lake: Storage):
    file = find_file(db, find_schema(db, user, name, "read"), file_id)
    # Always a download, so an uploaded web page can't run inside LakeDojo.
    return StreamingResponse(
        lake.read_file(str(file_id)),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{url_quote(file['name'], safe='')}",
            "Content-Length": str(file["size"]),
        },
    )


@router.delete("/schemas/{name}/files/{file_id}", status_code=204)
def delete_file(name: str, file_id: uuid.UUID, user: User, db: Db, lake: Storage):
    find_file(db, find_schema(db, user, name, "write"), file_id)
    db.execute("DELETE FROM files WHERE id = %s", [file_id])
    lake.delete_file(str(file_id))
