"""Saved queries, folders and favorites, and running SQL.

A saved query is private until its owner shares it. Sharing gives the text only:
whoever runs it needs their own access to the tables.
"""

import re
import time
import uuid
from contextlib import nullcontext
from typing import Annotated, Literal
from urllib.parse import quote

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from . import ai_query, catalog_sql, dashboard_sharing, query_log
from .access import LEVELS, Access, people_with_access, save_access
from .api import Db, SignedIn, User, mine, who
from .app_content import AppContent
from .catalog import Editor, find_schema, save_note
from .connections import remotes_for
from .dashboard_content import Dashboard
from .databricks_sql import split
from .lake import SAMPLE_ROWS, LakeError
from .lake import quote as quote_name
from .notebook_cells import Notebook
from .notebook_file import to_file
from .notebook_import import NotANotebook, read_notebook
from .runner import DataError, Stopped, Take, TooBusy
from .statement import VIEW_KINDS, WITHOUT_ENGINE, Statement, understand
from .views import attach, change, find_view, names_in, refuse_taken
from .who_changed import noted

router = APIRouter(prefix="/api")

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Sql = Annotated[str, StringConstraints(max_length=200_000, pattern=r"^[^\x00]*$")]
Content = Annotated[str, StringConstraints(max_length=2_000_000, pattern=r"^[^\x00]*$")]
NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
HISTORY = 100


class NewFolder(BaseModel):
    name: Title
    parent_id: int | None = None


class FolderChange(BaseModel):
    name: Title


class NewItem(BaseModel):
    kind: Literal["query", "notebook", "dashboard", "app"] = "query"
    name: Title
    content: Content
    folder_id: int | None = None


class ItemChange(BaseModel):
    version: int
    name: Title | None = None
    content: Content | None = None


class Move(BaseModel):
    folder_id: int | None


class Favorite(BaseModel):
    favorite: bool


Value = Annotated[str, StringConstraints(max_length=1000, pattern=r"^[^\x00]*$")]
Values = Annotated[dict[str, Value | None], Field(max_length=50)]


class NewRun(BaseModel):
    id: uuid.UUID
    sql: Sql
    values: Values = {}
    """For the names with a $ in the SQL."""
    item_id: int | None = None
    agreed: Annotated[int, Field(ge=0)] = 0
    """To how many questions to AI models the person said yes."""


ITEMS = """
    SELECT i.id, i.kind, i.name, i.version, i.everyone, i.updated_at, o.name AS owner, e.name AS updated_by,
        CASE WHEN i.owner_id = %(user)s THEN i.folder_id END AS folder_id,
        coalesce(m.favorite, false) AS favorite, m.opened_at,
        i.everyone IS NOT NULL OR EXISTS (SELECT FROM item_access WHERE item_id = i.id) AS shared,
        CASE
            WHEN i.owner_id = %(user)s THEN 'manage'
            WHEN %(role)s <> 'viewer' AND 'write' IN (i.everyone, a.level) THEN 'write'
            WHEN i.everyone IS NOT NULL OR a.level IS NOT NULL THEN 'read'
        END AS access
    FROM items i
    JOIN users o ON o.id = i.owner_id
    JOIN users e ON e.id = i.updated_by
    LEFT JOIN item_access a ON a.item_id = i.id AND a.user_id = %(user)s
    LEFT JOIN item_marks m ON m.item_id = i.id AND m.user_id = %(user)s
    WHERE i.workspace_id = %(workspace)s AND i.deleted_at IS NULL
        AND (i.owner_id = %(user)s OR i.everyone IS NOT NULL OR a.level IS NOT NULL)"""
# "Everyone" is everyone in the workspace. Someone who left it has no way in, whatever was shared with them.


def find_item(
    db: psycopg.Connection, user: dict, item_id: int, level: str, lock: str = "", kind: str | None = None
) -> dict:
    item = db.execute(f"{ITEMS} AND i.id = %(id)s {lock}", who(user, id=item_id)).fetchone()
    if not item or kind not in (None, item["kind"]):
        if not item and (other := elsewhere(db, user, item_id, kind)):
            raise HTTPException(404, f"This {other['kind']} is in the workspace {other['workspace']}.")
        raise HTTPException(404, f"This {kind or 'item'} does not exist, or it isn't shared with you.")
    if LEVELS[item["access"]] < LEVELS[level]:
        raise HTTPException(403, f"You can open this {item['kind']} but not change it. Save a copy instead.")
    return item


def elsewhere(db: psycopg.Connection, user: dict, item_id: int, kind: str | None) -> dict | None:
    """Where an item is that isn't in this workspace, for someone who may open it there. A link
    that a colleague sent doesn't always say."""
    return db.execute(
        """SELECT i.kind, w.name AS workspace FROM items i JOIN workspaces w ON w.id = i.workspace_id
           WHERE i.id = %(id)s AND i.deleted_at IS NULL AND coalesce(i.kind = %(kind)s, true)
               AND role_in(w.id, %(user)s) IS NOT NULL
               AND (i.owner_id = %(user)s OR i.everyone IS NOT NULL OR EXISTS
                   (SELECT FROM item_access WHERE item_id = i.id AND user_id = %(user)s))""",
        who(user, id=item_id, kind=kind),
    ).fetchone()


def check_content(kind: str, content: str) -> Notebook | None:
    """Returns the notebook, if it is one."""
    try:
        if kind == "dashboard":
            Dashboard.model_validate_json(content)
        if kind == "app":
            AppContent.model_validate_json(content)
        return Notebook.model_validate_json(content) if kind == "notebook" else None
    except ValidationError:
        raise HTTPException(422, f"This is not a valid {kind}.") from None


def check_folder(db: psycopg.Connection, user: dict, folder_id: int | None) -> None:
    """Also keeps the folder from being deleted while something is put in it."""
    if folder_id is None:
        return
    found = db.execute(
        "SELECT id FROM folders WHERE id = %s AND owner_id = %s AND workspace_id = %s FOR SHARE",
        [folder_id, *mine(user)],
    ).fetchone()
    if not found:
        raise HTTPException(404, "This folder does not exist.")


# Folders


@router.get("/folders")
def list_folders(user: User, db: Db):
    return db.execute(
        "SELECT id, parent_id, name FROM folders WHERE owner_id = %s AND workspace_id = %s "
        "ORDER BY lower(name)",
        mine(user),
    ).fetchall()


NAME_TAKEN = "There is already a folder with this name here."


@router.post("/folders", status_code=201)
def create_folder(new: NewFolder, user: User, db: Db):
    check_folder(db, user, new.parent_id)
    try:
        return db.execute(
            """INSERT INTO folders (owner_id, workspace_id, parent_id, name) VALUES (%s, %s, %s, %s)
               RETURNING id, parent_id, name""",
            [*mine(user), new.parent_id, new.name],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, NAME_TAKEN) from None


@router.patch("/folders/{folder_id}", status_code=204)
def rename_folder(folder_id: int, change: FolderChange, user: User, db: Db):
    check_folder(db, user, folder_id)
    try:
        db.execute("UPDATE folders SET name = %s WHERE id = %s", [change.name, folder_id])
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, NAME_TAKEN) from None


@router.delete("/folders/{folder_id}", status_code=204)
def delete_folder(folder_id: int, user: User, db: Db):
    check_folder(db, user, folder_id)
    try:
        # What is in the trash comes back at the top.
        db.execute(
            "UPDATE items SET folder_id = NULL WHERE folder_id = %s AND deleted_at IS NOT NULL", [folder_id]
        )
        db.execute("DELETE FROM folders WHERE id = %s", [folder_id])
    except psycopg.errors.ForeignKeyViolation:
        raise HTTPException(409, "Empty this folder first.") from None


# Saved queries


@router.get("/items")
def list_items(user: User, db: Db):
    return db.execute(f"{ITEMS} ORDER BY lower(i.name), i.id", who(user)).fetchall()


@router.post("/items", status_code=201)
def create_item(new: NewItem, user: User, db: Db):
    check_content(new.kind, new.content)
    check_folder(db, user, new.folder_id)
    item = db.execute(
        """INSERT INTO items (kind, owner_id, workspace_id, folder_id, name, content, updated_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        [new.kind, *mine(user), new.folder_id, new.name, new.content, user["id"]],
    ).fetchone()
    return open_item(item["id"], user, db)


class NotebookFile(BaseModel):
    name: Title
    text: Annotated[str, StringConstraints(max_length=50_000_000)]
    folder_id: int | None = None


@router.post("/notebooks/import", status_code=201)
def import_notebook(new: NotebookFile, user: User, db: Db):
    try:
        content, notes = read_notebook(new.text)
    except NotANotebook as problem:
        raise HTTPException(422, str(problem)) from None
    try:
        item = NewItem(kind="notebook", name=new.name, content=content, folder_id=new.folder_id)
    except ValidationError:
        raise HTTPException(422, "This notebook is too large.") from None
    return {"id": create_item(item, user, db)["id"], "notes": notes}


@router.get("/items/{item_id}/file")
def download_notebook(item_id: int, user: User, db: Db):
    """As a Jupyter file, without what the cells showed."""
    item = find_item(db, user, item_id, "read", kind="notebook")
    saved = db.execute("SELECT content FROM items WHERE id = %s", [item_id]).fetchone()
    name = quote(f"{item['name']}.ipynb", safe="")
    return Response(
        to_file(saved["content"]),
        media_type="application/x-ipynb+json",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"},
    )


@router.get("/items/{item_id}")
def open_item(item_id: int, user: User, db: Db):
    item = find_item(db, user, item_id, "read")
    db.execute(
        """INSERT INTO item_marks (item_id, user_id, opened_at) VALUES (%s, %s, now())
           ON CONFLICT (item_id, user_id) DO UPDATE SET opened_at = now()""",
        [item_id, user["id"]],
    )
    return {**item, **db.execute("SELECT content FROM items WHERE id = %s", [item_id]).fetchone()}


@router.patch("/items/{item_id}")
def change_item(item_id: int, change: ItemChange, user: User, db: Db):
    item = find_item(db, user, item_id, "write", "FOR UPDATE OF i")
    if item["version"] != change.version:
        raise HTTPException(
            409,
            f"{item['updated_by']} changed this {item['kind']} after you opened it. Save yours as a copy.",
        )
    if change.content is not None:
        keep_version(db, item_id, change.content, user)
        if item["kind"] == "dashboard":
            before = db.execute("SELECT content FROM items WHERE id = %s", [item_id]).fetchone()
    if change.content is not None and (notebook := check_content(item["kind"], change.content)):
        db.execute(
            "DELETE FROM cell_results WHERE item_id = %s AND NOT cell_id = ANY(%s)",
            [item_id, [cell.id for cell in notebook.cells]],
        )
    db.execute(
        """UPDATE items SET name = coalesce(%s, name), content = coalesce(%s, content),
               version = version + 1, updated_by = %s, updated_at = now() WHERE id = %s""",
        [change.name, change.content, user["id"], item_id],
    )
    if change.content is not None and item["kind"] == "dashboard":
        dashboard_sharing.changed(db, item_id, user, before["content"], change.content)
    return open_item(item_id, user, db)


MANY_VERSIONS = 100


def keep_version(db: psycopg.Connection, item_id: int, content: str, user: dict, apart: bool = False) -> None:
    """Call this just before the item gets this text. The page saves while people type, so what one person
    changes within ten minutes is one version, except when much of the text goes. `apart`: always another."""
    item = db.execute(
        "SELECT version, content, updated_by, updated_at FROM items WHERE id = %s", [item_id]
    ).fetchone()
    if item["content"] == content:
        return
    last = db.execute(
        """SELECT version, user_id, length(content) AS size, began_at > now() - INTERVAL '10 minutes' AS new
           FROM item_versions WHERE item_id = %s ORDER BY version DESC LIMIT 1""",
        [item_id],
    ).fetchone()
    if not last:
        # The text from before there were versions, or as it was made.
        db.execute(
            "INSERT INTO item_versions VALUES (%s, %s, %s, %s, %s, %s)",
            [item_id, item["version"], item["content"], item["updated_by"], *[item["updated_at"]] * 2],
        )
        last = {"new": False}
    if not apart and last["new"] and last["user_id"] == user["id"] and len(content) >= last["size"] * 0.7:
        db.execute(
            """UPDATE item_versions SET version = %s, content = %s, saved_at = now()
               WHERE item_id = %s AND version = %s""",
            [item["version"] + 1, content, item_id, last["version"]],
        )
        return
    db.execute(
        "INSERT INTO item_versions (item_id, version, content, user_id) VALUES (%s, %s, %s, %s)",
        [item_id, item["version"] + 1, content, user["id"]],
    )
    db.execute(
        """DELETE FROM item_versions WHERE item_id = %(item)s AND version <=
           (SELECT version FROM item_versions WHERE item_id = %(item)s
            ORDER BY version DESC OFFSET %(many)s LIMIT 1)""",
        {"item": item_id, "many": MANY_VERSIONS},
    )


@router.put("/items/{item_id}/folder", status_code=204)
def move_item(item_id: int, move: Move, user: User, db: Db):
    find_item(db, user, item_id, "manage")
    check_folder(db, user, move.folder_id)
    db.execute("UPDATE items SET folder_id = %s WHERE id = %s", [move.folder_id, item_id])


@router.delete("/items/{item_id}", status_code=204)
def delete_item(item_id: int, user: SignedIn, request: Request):
    """Into the trash. See trash.py."""
    state = request.app.state
    with state.pool.connection() as db:
        item = find_item(db, user, item_id, "manage")
        db.execute(
            "UPDATE items SET deleted_at = now(), deleted_by = %s WHERE id = %s", [user["id"], item_id]
        )
        # The app can't be opened from the trash. What it keeps stays until it is deleted there.
        db.execute("DELETE FROM deployments WHERE item_id = %s", [item_id])
    if item["kind"] == "app":
        state.apps.stop(item_id)


@router.put("/items/{item_id}/favorite", status_code=204)
def mark_favorite(item_id: int, mark: Favorite, user: User, db: Db):
    find_item(db, user, item_id, "read")
    db.execute(
        """INSERT INTO item_marks (item_id, user_id, favorite) VALUES (%s, %s, %s)
           ON CONFLICT (item_id, user_id) DO UPDATE SET favorite = excluded.favorite""",
        [item_id, user["id"], mark.favorite],
    )


@router.get("/items/{item_id}/access")
def show_access(item_id: int, user: Editor, db: Db):
    item = find_item(db, user, item_id, "manage")
    people = people_with_access(db, "item", item_id, user)
    return {"everyone": item["everyone"], "owner": item["owner"], "people": people}


@router.put("/items/{item_id}/access", status_code=204)
def change_access(item_id: int, access: Access, user: Editor, db: Db):
    find_item(db, user, item_id, "manage", "FOR UPDATE OF i")
    save_access(db, "item", item_id, access, user)


# Running SQL


@router.get("/items/{item_id}/runs")
def item_runs(item_id: int, user: User, db: Db):
    """Everyone's runs of this query. Errors can quote data, so only your own are shown."""
    find_item(db, user, item_id, "read")
    return db.execute(
        """SELECT r.id, u.name AS person, status, row_count, started_at, seconds, sql,
                  CASE WHEN r.user_id = %s THEN error END AS error
           FROM runs r JOIN users u ON u.id = r.user_id
           WHERE item_id = %s ORDER BY started_at DESC LIMIT %s""",
        [user["id"], item_id, HISTORY],
    ).fetchall()


@router.get("/runs")
def my_runs(user: User, db: Db):
    return db.execute(
        """SELECT r.id, %s::text AS person, status, row_count, started_at, seconds, sql, error
           FROM runs r WHERE user_id = %s AND workspace_id = %s
               AND NOT EXISTS (SELECT FROM items WHERE id = r.item_id AND kind IN ('dashboard', 'app'))
           ORDER BY started_at DESC LIMIT %s""",
        [user["name"], *mine(user), HISTORY],
    ).fetchall()


@router.post("/runs")
def run_sql(new: NewRun, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        item_id = None
        if new.item_id is not None:
            find_item(db, user, new.item_id, "read")
            saved = db.execute("SELECT content FROM items WHERE id = %s", [new.item_id]).fetchone()
            item_id = new.item_id if saved["content"].strip() == new.sql.strip() else None
    return run_and_record(
        state, user, new.id, new.sql, item_id, values=new.values, agreed=new.agreed, source="sql"
    )


# These make the table when it isn't there.
NEW_TABLE = ("create", "replace", "copy", "make")


def run_and_record(
    state,
    user: dict,
    run_id: uuid.UUID,
    sql: str,
    item_id: int | None = None,
    keep: int = 0,
    for_job: bool = False,
    values: dict[str, str | None] | None = None,
    minutes: float | None = None,
    agreed: int | None = None,
    *,
    source: query_log.Source,
) -> dict:
    """Checks the person's rights, runs the SQL and writes it in the history. `agreed`: how many questions
    to AI models the person said yes to. Without it, the SQL can't ask any. `source`: where it came from,
    for the log of the admins."""
    with state.pool.connection() as db:
        try:
            db.execute(
                "INSERT INTO runs (id, user_id, workspace_id, item_id, sql) VALUES (%s, %s, %s, %s, %s)",
                [run_id, *mine(user), item_id, sql],
            )
            query_log.begin(db, user, run_id, source, sql, item_id)
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, "This run was already started.") from None

    started = time.monotonic()
    result = {"kind": None, "columns": [], "rows": [], "row_count": None, "more": False}
    status, error, quotes_data = "failed", "Something went wrong on the server.", False
    asked = {"note": None, "needs_yes": None}
    try:
        limits = {"for_job": for_job, "minutes": minutes}
        result |= _run_text(state, user, run_id, sql, keep, values or {}, agreed, asked, limits)
        status, error = "done", None
    except (LakeError, TooBusy) as problem:
        error, quotes_data = str(problem), isinstance(problem, DataError)
        asked["needs_yes"] = getattr(problem, "questions", None)
    except HTTPException as problem:
        error = problem.detail
    except Stopped:
        status, error = "stopped", None
    finally:
        seconds = time.monotonic() - started
        with state.pool.connection() as db:
            db.execute(
                "UPDATE runs SET status = %s, error = %s, row_count = %s, seconds = %s WHERE id = %s",
                [status, error, result["row_count"], seconds, run_id],
            )
            query_log.end(db, run_id, status, seconds)
    return {
        "id": run_id,
        "status": status,
        "error": error,
        "error_quotes_data": quotes_data,
        "seconds": seconds,
        **asked,
        **result,
    }


def _run_text(state, user, run_id, sql, keep, values, agreed, asked, limits) -> dict:
    """One statement, or several with ; between them. Then the last one gives the result, and what was
    done stays when a later one fails."""
    statements, schema, done = split(sql), "", []
    if len(statements) == 1:
        return _run_statement(state, user, run_id, sql, "", keep, values, agreed, asked, limits)
    result: dict = {}
    with state.runner.script(run_id, user["id"]) as is_stopped:
        for number, one in enumerate(statements, 1):
            if is_stopped():
                raise Stopped()
            try:
                last = number == len(statements)
                found = _run_statement(
                    state,
                    user,
                    run_id,
                    one,
                    schema,
                    keep if last else 0,
                    values,
                    None,
                    asked,
                    limits,
                    len(statements),
                )
            except HTTPException as problem:
                raise LakeError(f"Statement {number} of {len(statements)}: {problem.detail}") from None
            except LakeError as problem:
                raise type(problem)(f"Statement {number} of {len(statements)}: {problem}") from problem
            schema = found.pop("use", schema)
            done.append({"kind": found["kind"], "row_count": found["row_count"]})
            result = found
    return result | {"steps": done}


def _run_statement(
    state, user, run_id, sql, schema, keep, values, agreed, asked, limits, of: int = 1
) -> dict:
    statement = understand(sql, schema=schema)
    kind = statement.kind
    if kind == "use":
        if of == 1:
            raise LakeError(
                "USE counts for the statements that run together with it. Put it above them with a ; after "
                "it, or write each table as schema.table."
            )
        with state.pool.connection() as db:
            find_schema(db, user, statement.new_name, "read")
        return {"kind": kind, **catalog_sql.NOTHING, "use": statement.new_name}
    check_rights(state, user, statement)
    if statement.nothing:
        return {"kind": kind, **catalog_sql.NOTHING, "nothing": statement.nothing}
    remotes = remotes_for(state, user, statement)
    if kind in WITHOUT_ENGINE:
        found = catalog_sql.run(state, user, statement)
    elif kind in VIEW_KINDS:
        found = change(state, user, run_id, statement, **limits)
    elif statement.asks:
        if agreed is None:
            raise LakeError(ai_query.NOT_HERE if of == 1 else "Run the statement with ai_query on its own.")
        with state.ai.open(user, agreed, lambda: False) as asking:
            try:
                found = _run(state, user, run_id, statement, keep, limits, remotes, values, asking)
            finally:
                asked["note"] = asking.summary()
    else:
        found = _run(state, user, run_id, statement, keep, limits, remotes, values)
    if statement.description and kind in ("make", "replace"):
        with state.pool.connection() as db:
            home = find_schema(db, user, statement.target[0], "write")
            save_note(db, home["id"], statement.target[1], statement.description)
    more = {"left_out": statement.left_out} if statement.left_out else {}
    if statement.ran_as and kind not in ("update", "delete"):
        more["ran_as"] = statement.ran_as
    return {"kind": kind, **found, **more}


def _run(state, user, run_id, statement, keep, limits, remotes, values, asking=None) -> dict:
    with noted(state, user, *statement.target, statement.kind) if statement.target else nullcontext():
        return state.runner.run(
            run_id, user["id"], statement, keep, remotes=remotes, values=values, asking=asking, **limits
        )


def read_table(state, user: dict, run_id: uuid.UUID, table: tuple[str, str], take: Take) -> dict:
    """Gives all rows of a table or view that this person may read to `take`, for a job."""
    statement = understand(f"SELECT * FROM {'.'.join(map(quote_name, table))}")
    check_rights(state, user, statement)
    if statement.asks:
        raise LakeError("This view asks an AI model for each row. Make a table of it first.")
    return state.runner.run(
        run_id,
        user["id"],
        statement,
        for_job=True,
        remotes=remotes_for(state, user, statement),
        minutes=state.runner.job_minutes,
        take=take,
    )


def check_rights(state, user: dict, statement: Statement) -> None:
    with state.pool.connection() as db:
        if statement.target:
            find_schema(db, user, statement.target[0], "write")
        if statement.schema and statement.kind not in WITHOUT_ENGINE:
            find_schema(db, user, statement.schema, "read")
        for schema in {schema for schema, _ in statement.reads}:
            find_schema(db, user, schema, "read")
        used = {schema for schema, _ in [*statement.reads, *[statement.target] * bool(statement.target)]}
        views = {(schema, view) for schema, inside in names_in(db, list(used)).items() for view in inside}
        if statement.kind in NEW_TABLE and not (statement.unless and statement.target in views):
            refuse_taken(db, *statement.target)
    if statement.unless and statement.target and _nothing_to_do(state, statement, views):
        return
    if statement.kind == "undrop":
        return
    makes = statement.kind in (*NEW_TABLE, "create_view", "replace_view")
    new = statement.new_name if statement.kind == "rename" else makes and statement.target[1]
    if new and not NAME.fullmatch(new):
        what = "view" if statement.kind in VIEW_KINDS else "table"
        raise LakeError(f"Use lowercase letters, digits and _ in the {what} name, starting with a letter.")
    needed = set(statement.reads) - views
    if statement.target and not makes:
        path, is_view = ".".join(statement.target), statement.target in views
        if statement.kind == "drop_view" and not is_view:
            raise LakeError(f"There is no view called {path}.")
        if statement.kind == "drop" and is_view:
            raise LakeError(f"{path} is a view. Delete it with DROP VIEW {path}.")
        if statement.kind not in ("drop_view", "describe"):
            if is_view:
                raise LakeError(
                    f"{path} is a view, so its rows can't be changed. Change the table behind it."
                )
        if not is_view:
            needed.add(statement.target)
    asked = {schema for schema, _ in needed}
    if makes and statement.kind in VIEW_KINDS:
        asked.add(statement.target[0])
    tables = {schema: state.lake.tables(schema) for schema in asked}
    for schema, table in sorted(needed):
        if table not in tables[schema]:
            raise LakeError(f"There is no table called {table} in the schema {schema}.")
    if makes and statement.kind in VIEW_KINDS:
        schema, name = statement.target
        if name in tables[schema]:
            raise LakeError(f"There is already a table called {name} in {schema}. Choose another name.")
        if statement.kind == "create_view" and statement.target in views:
            raise LakeError(
                f"There is already a view called {name} in {schema}. Use CREATE OR REPLACE VIEW to change it."
            )
    attach(state, user, statement)


def _nothing_to_do(state, statement: Statement, views: set[tuple[str, str]]) -> bool:
    """For IF EXISTS and IF NOT EXISTS."""
    schema, name = statement.target
    path, is_view = f"{schema}.{name}", statement.target in views
    there = is_view or name in state.lake.tables(schema)
    if statement.kind in (*NEW_TABLE, "create_view"):
        statement.nothing = f"{path} is already there, so nothing changed." if there else ""
    else:
        statement.nothing = "" if there else f"There is no {path}, so nothing changed."
    return bool(statement.nothing)


@router.get("/schemas/{name}/tables/{view}/rows")
def rows_of_view(name: str, view: str, user: SignedIn, request: Request):
    """The first rows of a view, as they are now."""
    state = request.app.state
    with state.pool.connection() as db:
        find_schema(db, user, name, "read")
        if not find_view(db, name, view):
            raise HTTPException(404, "This view does not exist.")
    try:
        statement = understand(f"SELECT * FROM {quote_name(name)}.{quote_name(view)} LIMIT {SAMPLE_ROWS}")
        check_rights(state, user, statement)
        found = state.runner.run(uuid.uuid4(), user["id"], statement)
    except (LakeError, TooBusy) as problem:
        raise HTTPException(422, str(problem)) from None
    except Stopped:
        raise HTTPException(422, "This was stopped.") from None
    return {key: found[key] for key in ("columns", "rows")}


@router.post("/runs/{run_id}/stop", status_code=204)
def stop_run(run_id: uuid.UUID, user: User, request: Request):
    if not request.app.state.runner.stop(run_id, user["id"]):
        raise HTTPException(404, "This query is not running any more.")
