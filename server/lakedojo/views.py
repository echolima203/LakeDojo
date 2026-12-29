"""Views: a SELECT with a name, which runs each time that someone reads it.

As in Databricks, a view reads with the rights of the person who made it. So whoever may read the
schema of a view sees its result, also without access to the tables behind it. When someone else
replaces it, it is theirs, and reads with their rights.
"""

import uuid

import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .api import USER_FIELDS
from .lake import LakeError, friendly_type
from .statement import Statement, View, understand

Name = tuple[str, str]
MAX_VIEWS = 50
"""In one query, counting the views that a view reads."""


def names_in(db: psycopg.Connection, schemas: list[str]) -> dict[str, list[str]]:
    """The names of the views in each of these schemas."""
    rows = db.execute(
        """SELECT s.name AS schema, v.name FROM views v JOIN schemas s ON s.id = schema_id
           WHERE s.name = ANY(%s) ORDER BY v.name""",
        [schemas],
    )
    found: dict[str, list[str]] = {}
    for row in rows:
        found.setdefault(row["schema"], []).append(row["name"])
    return found


def find_view(db: psycopg.Connection, schema: str, name: str) -> dict | None:
    return db.execute(
        """SELECT v.sql, v.names, v.columns, v.changed_at, v.maker_id, u.name AS maker
           FROM views v JOIN schemas s ON s.id = schema_id JOIN users u ON u.id = maker_id
           WHERE s.name = %s AND v.name = %s""",
        [schema, name],
    ).fetchone()


def version(state, schema: str, name: str) -> str:
    """Of a view or a table as it is now. Empty when there is none."""
    with state.pool.connection() as db:
        if view := find_view(db, schema, name):
            return f"view {view['changed_at'].timestamp()}"
    return state.lake.version(schema, name) if name in state.lake.tables(schema) else ""


def columns_of(state, schema: str, name: str) -> list[dict]:
    """Of a table or a view. For a view, those that it had when it was made."""
    with state.pool.connection() as db:
        view = find_view(db, schema, name)
    if view:
        return [{"name": one["name"], "type": one["type"]} for one in view["columns"]]
    return state.lake.columns(schema, name)


def refuse_taken(db: psycopg.Connection, schema: str, name: str) -> None:
    """A table and a view can't have the same name."""
    if find_view(db, schema, name):
        raise LakeError(f"There is already a view called {name} in {schema}. Choose another name.")


def maker_here(db: psycopg.Connection, maker_id: int, user: dict) -> dict:
    """The person who made a view, for what they may read. The catalog is the same in every workspace, so
    they need not be in the workspace of the person who reads. What is closed there stays closed."""
    maker = db.execute(f"SELECT {USER_FIELDS} FROM users WHERE id = %s", [maker_id]).fetchone()
    admin = maker["role"] == "admin"
    return maker | {
        "admin": admin,
        "role": "admin" if admin else "viewer",
        "manages": False,
        "workspace": user["workspace"],
        "workspace_name": user["workspace_name"],
    }


def attach(state, user: dict, statement: Statement) -> None:
    """Finds the views that a statement reads, and makes it read what stands for them."""
    if not statement.reads or statement.views:
        return
    views: dict[Name, View] = {}
    makers: dict[Name, dict] = {}

    def add(db: psycopg.Connection, name: Name, inside: tuple[Name, ...]) -> None:
        if name in inside:
            raise LakeError(f"The view {'.'.join(name)} would read itself.")
        if name in views or not (row := find_view(db, *name)):
            return
        found = understand(row["sql"])
        for other in sorted(found.reads):
            add(db, other, (*inside, name))
        if len(views) >= MAX_VIEWS:
            raise LakeError(f"This reads more than {MAX_VIEWS} views.")
        place = f"view_{len(views)}"
        views[name] = View(".".join(name), place, found, row["names"], row["columns"], row["maker"])
        makers[name] = maker_here(db, row["maker_id"], user)

    being_made = (statement.target,) if statement.kind in ("create_view", "replace_view") else ()
    with state.pool.connection() as db:
        for name in sorted(statement.reads):
            add(db, name, being_made)
    if not views:
        return
    places = {name: view.place for name, view in views.items()}
    for name, view in views.items():
        view.statement = _ready(view.statement.text, places, view.place)
        maker = makers[name]
        try:
            if not maker["active"]:
                raise HTTPException(403)
            view.remotes = _may_read(state, maker, view.statement)
        except HTTPException:
            raise LakeError(
                f"The view {view.path} doesn't work any more, because {view.maker}, who made it, can't read "
                "everything behind it now. Someone who can has to replace it."
            ) from None
        view.closed = maker["id"] != user["id"] and not _can_read(state, user, view.statement)
    ready = understand(statement.text, places)
    statement.sql, statement.outside = ready.sql, ready.outside
    statement.views = list(views.values())


def _ready(sql: str, places: dict[Name, str], place: str) -> Statement:
    statement = understand(sql, places, f"{place}_")
    for table in statement.outside:
        table.first_rows = False  # What reads the view can need all of them.
    return statement


def _may_read(state, user: dict, statement: Statement) -> dict:
    """What this person needs to read it. Raises an HTTPException when something is not for them."""
    from .catalog import find_schema  # they need this file first
    from .connections import remotes_for

    with state.pool.connection() as db:
        for schema in {schema for schema, _ in statement.reads}:
            find_schema(db, user, schema, "read")
    return remotes_for(state, user, statement)


def _can_read(state, user: dict, statement: Statement) -> bool:
    try:
        _may_read(state, user, statement)
    except HTTPException:
        return False
    return True


def text_for(state, user: dict, view: dict) -> str | None:
    """The SQL of a view, for its maker and for people who may read everything that it reads. To the
    others it would tell names of tables, columns and values that are not for them."""
    if view["maker_id"] == user["id"]:
        return view["sql"]
    try:
        return view["sql"] if _can_read(state, user, understand(view["sql"])) else None
    except LakeError:
        return None


def change(state, user: dict, run_id: uuid.UUID, statement: Statement, **limits) -> dict:
    """Makes, replaces or deletes a view. The rights are already checked."""
    schema, name = statement.target
    nothing = {"columns": [], "rows": [], "row_count": None, "more": False}
    if statement.kind == "drop_view":
        with state.pool.connection() as db:
            db.execute(
                "DELETE FROM views v USING schemas s WHERE s.id = schema_id AND s.name = %s AND v.name = %s",
                [schema, name],
            )
        return nothing
    if statement.params:
        raise LakeError("Values with a $ only work in a SELECT.")
    columns = _try(state, user, run_id, statement, limits)
    with state.pool.connection() as db:
        saved = db.execute(
            """INSERT INTO views (schema_id, name, sql, names, columns, maker_id)
               SELECT id, %s, %s, %s, %s, %s FROM schemas WHERE name = %s
               ON CONFLICT (schema_id, name) DO UPDATE SET sql = excluded.sql, names = excluded.names,
                   columns = excluded.columns, maker_id = excluded.maker_id, changed_at = clock_timestamp()
                   WHERE %s
               RETURNING name""",
            [
                name,
                statement.rest.strip(),
                statement.columns,
                Jsonb(columns),
                user["id"],
                schema,
                statement.kind == "replace_view",
            ],
        ).fetchone()
    if not saved:
        raise LakeError(f"There is already a view called {name} in {schema}.")
    return nothing


def _try(state, user: dict, run_id: uuid.UUID, statement: Statement, limits: dict) -> list[dict]:
    """The columns of a new view. This is also how we know that it works."""
    places = {tuple(view.path.split(".")): view.place for view in statement.views}
    inside = _ready(statement.rest, places, "new_view")
    for table in inside.outside:
        # The columns are the same with one row, and another database can be slow or cost money.
        table.conditions, table.all_conditions, table.limit = [], True, 1
    path = ".".join(statement.target)
    new = View(path, "new_view", inside, statement.columns, [], user["name"], _may_read(state, user, inside))
    ask = Statement(
        "select",
        "SELECT column_name, column_type FROM (DESCRIBE temp.main.new_view)",
        views=[*statement.views, new],
    )
    found = state.runner.run(run_id, user["id"], ask, **limits)["rows"]
    return [{"name": column, "type": friendly_type(kind), "kind": kind} for column, kind in found]
