"""Statements about more than the rows of a table: schemas, the trash, versions and descriptions, and
information_schema. LakeDojo does these itself, with the same rules as its pages."""

import duckdb
import psycopg
import pyarrow

from . import trash
from .api import ROLES
from .catalog import NewSchema, create_schema, delete_schema, find_schema, save_note, visible_schemas
from .lake import LakeError
from .statement import Statement
from .views import find_view, names_in, text_for
from .who_changed import noted

NOTHING = {"columns": [], "rows": [], "row_count": None, "more": False}


def run(state, user: dict, statement: Statement) -> dict:
    """What statement.py calls WITHOUT_ENGINE. The rights on a table are already checked."""
    match statement.kind:
        case "create_schema":
            return _create_schema(state, user, statement)
        case "drop_schema":
            return _drop_schema(state, user, statement)
        case "history":
            return _history(state, user, statement)
        case "restore":
            return _restore(state, user, statement)
        case "undrop":
            schema, name = statement.target
            trash.put_back(state, schema, trash.newest(state, schema, name), name)
        case "drop" | "drop_view":
            trash.throw_away(state, user, *statement.target)
        case "rename":
            trash.rename(state, *statement.target, statement.new_name)
        case "describe":
            schema, name = statement.target
            with state.pool.connection() as db:
                save_note(db, find_schema(db, user, schema, "write")["id"], name, statement.description)
    return NOTHING


def _schema_there(db: psycopg.Connection, name: str) -> bool:
    return db.execute("SELECT FROM schemas WHERE name = %s", [name]).fetchone() is not None


def _create_schema(state, user: dict, statement: Statement) -> dict:
    if ROLES[user["role"]] < ROLES["editor"]:
        raise LakeError("This needs the editor role.")
    with state.pool.connection() as db:
        if statement.unless and _schema_there(db, statement.new_name):
            find_schema(db, user, statement.new_name, "read")
            return NOTHING | {"nothing": f"The schema {statement.new_name} is already there."}
        try:
            new = NewSchema(name=statement.new_name, description=statement.description)
        except ValueError:
            raise LakeError(
                "Use lowercase letters, digits and _ in the name of a schema, starting with a letter."
            ) from None
        create_schema(new, user, db, state.lake)
    return NOTHING


def _drop_schema(state, user: dict, statement: Statement) -> dict:
    with state.pool.connection() as db:
        if statement.unless and not _schema_there(db, statement.new_name):
            return NOTHING | {"nothing": f"There is no schema {statement.new_name}."}
        delete_schema(statement.new_name, user, db, state.lake)
    return NOTHING


def _history(state, user: dict, statement: Statement) -> dict:
    from .table_history import SHOWN, history  # it needs the trash, which needs the catalog

    [(schema, name)] = statement.reads
    with state.pool.connection() as db:
        found = history(db, state.lake, find_schema(db, user, schema, "read"), name)
    columns = {
        "version": "text",
        "timestamp": "date and time",
        "person": "text",
        "operation": "text",
        "rows": "whole number",
    }
    rows = [
        [one["id"], f"{one['at']:%Y-%m-%d %H:%M:%S}", one["person"], one["action"], one["rows"]]
        for one in found[:SHOWN]
    ]
    return {
        "columns": [{"name": column, "type": kind} for column, kind in columns.items()],
        "rows": [[None if value is None else str(value) for value in row] for row in rows],
        "row_count": len(rows),
        "more": len(found) > SHOWN,
    }


def _restore(state, user: dict, statement: Statement) -> dict:
    schema, name = statement.target
    version = statement.rest.strip()
    found = next((one for one in state.lake.versions(schema, name) if one["id"] == version), None)
    if not found:
        raise LakeError(
            f"{schema}.{name} has no version {version}. "
            f"DESCRIBE HISTORY {schema}.{name} shows those that it has."
        )
    if version == state.lake.version(schema, name):
        raise LakeError("The table already has this version.")
    try:
        with noted(state, user, schema, name, "restore", found["at"]):
            state.lake.go_back(schema, name, version)
    except duckdb.TransactionException:
        raise LakeError("Others are changing this table right now. Run it again.") from None
    return NOTHING


# information_schema


def facts(state, user: dict, wanted: set[str]) -> dict[str, pyarrow.Table]:
    """What this person may see of it."""
    with state.pool.connection() as db:
        schemas = visible_schemas(db, user)
        names = [schema["name"] for schema in schemas]
        views = names_in(db, names)
        notes = {
            (row["schema"], row["table_name"]): row["description"]
            for row in db.execute(
                """SELECT s.name AS schema, table_name, n.description
                   FROM table_notes n JOIN schemas s ON s.id = schema_id WHERE s.name = ANY(%s)""",
                [names],
            )
        }
        shown_views = [(schema, find_view(db, schema, view)) for schema in views for view in views[schema]]
    view_names = [(schema, view) for schema in views for view in views[schema]]
    tables = [(schema, table) for schema in names for table in state.lake.tables(schema)]
    found: dict[str, list[dict]] = {}
    if "schemata" in wanted:
        found["schemata"] = [
            {
                "catalog_name": "lake",
                "schema_name": schema["name"],
                "schema_owner": schema["owner"],
                "comment": schema["description"],
            }
            for schema in schemas
        ]
    if "tables" in wanted:
        found["tables"] = [
            {
                "table_catalog": "lake",
                "table_schema": schema,
                "table_name": name,
                "table_type": kind,
                "comment": notes.get((schema, name), ""),
            }
            for kind, some in (("TABLE", tables), ("VIEW", view_names))
            for schema, name in sorted(some)
        ]
    if "columns" in wanted:
        found["columns"] = [
            {
                "table_catalog": "lake",
                "table_schema": schema,
                "table_name": name,
                "column_name": column,
                "ordinal_position": place,
                "data_type": kind,
            }
            for schema, name, columns in [
                *((*table, state.lake.engine_columns(*table)) for table in tables),
                *(
                    (schema, name, [(one["name"], one["kind"]) for one in view["columns"]])
                    for (schema, name), (_, view) in zip(view_names, shown_views, strict=True)
                    if view
                ),
            ]
            for place, (column, kind) in enumerate(columns, 1)
        ]
    if "views" in wanted:
        found["views"] = [
            {
                "table_catalog": "lake",
                "table_schema": schema,
                "table_name": name,
                "view_definition": text_for(state, user, view),
            }
            for (schema, name), (_, view) in zip(view_names, shown_views, strict=True)
            if view
        ]
    return {part: pyarrow.Table.from_pylist(rows, SHAPES[part]) for part, rows in found.items()}


def _shape(*names: str) -> pyarrow.Schema:
    return pyarrow.schema(
        [(name, pyarrow.int64() if name == "ordinal_position" else pyarrow.string()) for name in names]
    )


SHAPES = {
    "schemata": _shape("catalog_name", "schema_name", "schema_owner", "comment"),
    "tables": _shape("table_catalog", "table_schema", "table_name", "table_type", "comment"),
    "columns": _shape(
        "table_catalog", "table_schema", "table_name", "column_name", "ordinal_position", "data_type"
    ),
    "views": _shape("table_catalog", "table_schema", "table_name", "view_definition"),
}
