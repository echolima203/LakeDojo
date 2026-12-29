"""The names of everything a person can open. The page finds the matches while they type."""

from fastapi import APIRouter, Request

from .alerts import list_alerts
from .api import SignedIn
from .catalog import visible_schemas
from .connections import known_tables, list_connections
from .jobs import list_jobs
from .metrics import list_metrics
from .views import names_in
from .workspace import list_folders, list_items

router = APIRouter(prefix="/api")

MAX_FOUND = 100


def _connected(tables: list[dict]) -> list[dict]:
    return [
        {"kind": "connected", "name": t["name"], "schema": t["schema"], "of": t["connection"]} for t in tables
    ]


@router.get("/names/connected")
def find_connected(words: str, user: SignedIn, request: Request):
    """A database can have too many tables for the list below. These are the best of all of them."""
    with request.app.state.pool.connection() as db:
        found = known_tables(request.app.state, user, db, words)
    first = words.lower().split()[:1]
    found.sort(key=lambda t: (not t["name"].lower().startswith(tuple(first)), len(t["name"]), t["name"]))
    return _connected(found[:MAX_FOUND])


@router.get("/names")
def list_names(user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        names = [
            {"kind": item["kind"], "id": item["id"], "name": item["name"], "of": item["owner"]}
            for item in list_items(user, db)
        ]
        names += [{"kind": "folder", "id": row["id"], "name": row["name"]} for row in list_folders(user, db)]
        names += [{"kind": "job", "id": row["id"], "name": row["name"]} for row in list_jobs(user, db)]
        names += [{"kind": "alert", "id": row["id"], "name": row["name"]} for row in list_alerts(user, db)]
        names += [{"kind": "metric", "id": row["id"], "name": row["name"]} for row in list_metrics(db, user)]
        names += [{"kind": "connection", "name": row["name"]} for row in list_connections(user, db)]
        names += _connected(known_tables(state, user, db))
        schemas = [schema["name"] for schema in visible_schemas(db, user)]
        files = db.execute(
            """SELECT 'file' AS kind, f.name, s.name AS of FROM files f JOIN schemas s ON s.id = schema_id
               WHERE s.name = ANY(%s) ORDER BY lower(f.name)""",
            [schemas],
        ).fetchall()
        views = names_in(db, schemas)
    names += [{"kind": "schema", "name": schema} for schema in schemas]
    names += [
        {"kind": "table", "name": table, "of": schema}
        for schema in schemas
        for table in state.lake.tables(schema)
    ]
    names += [{"kind": "view", "name": view, "of": schema} for schema in views for view in views[schema]]
    return names + files
