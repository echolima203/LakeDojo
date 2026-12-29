"""Dashboards: queries shown as numbers, charts and tables.

Sharing a dashboard doesn't share its tables: everyone needs their own access to them. That is
checked each time, also when the answer was saved before.
"""

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

from .api import SignedIn
from .connections import remotes_for
from .dashboard_content import Dashboard
from .lake import LakeError
from .statement import understand
from .workspace import Values, check_rights, find_item, run_and_record

router = APIRouter(prefix="/api/dashboards")

KEEP_MINUTES = 60
MAX_SAVED = 2_000_000
# Dashboards run many queries at once. This leaves room for people who are writing their own.
places = threading.BoundedSemaphore(4)
WAIT_SECONDS = 60


class Wanted(BaseModel):
    widget: Annotated[str, StringConstraints(max_length=40)] = ""
    filter: Annotated[str, StringConstraints(max_length=41)] = ""
    """Its choices."""
    values: Values = {}
    refresh: bool = False


@router.post("/{item_id}/results")
def show_result(item_id: int, wanted: Wanted, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        find_item(db, user, item_id, "read", kind="dashboard")
        saved = db.execute("SELECT content FROM items WHERE id = %s", [item_id]).fetchone()
    dashboard = Dashboard.model_validate_json(saved["content"])
    queries = {widget.id: widget.sql for widget in dashboard.widgets} if wanted.widget else {}
    if wanted.filter:
        queries = {one.name: one.sql for one in dashboard.filters}
    sql = queries.get(wanted.widget or wanted.filter)
    if sql is None:
        raise HTTPException(404, "This isn't on the dashboard any more. Reload the page.")
    try:
        statement = understand(sql)
        if statement.kind != "select":
            raise LakeError("A dashboard can only read. Use a SELECT.")
        check_rights(state, user, statement)
        remotes_for(state, user, statement)
    except LakeError as problem:
        return _failed(str(problem))
    except HTTPException as problem:
        return _failed(problem.detail)

    values = {name: wanted.values.get(name) for name in sorted(statement.params)}
    key = hashlib.sha256(json.dumps([sql, values]).encode()).hexdigest()
    if not wanted.refresh and (found := _saved(state, item_id, key)):
        return found
    if not places.acquire(timeout=WAIT_SECONDS):
        return _failed("LakeDojo is busy. Refresh in a moment.")
    try:
        # Someone else may have asked for the same while this one waited.
        if not wanted.refresh and (found := _saved(state, item_id, key)):
            return found
        run = run_and_record(state, user, uuid.uuid4(), sql, item_id, for_job=True, values=values)
    finally:
        places.release()
    if run["status"] != "done":
        return _failed(run["error"] or "This was stopped.")
    result = {"status": "done", "error": None, **{key: run[key] for key in ("columns", "rows", "more")}}
    if len(json.dumps(result)) <= MAX_SAVED:
        with state.pool.connection() as db:
            db.execute(
                "DELETE FROM dashboard_results WHERE saved_at < now() - make_interval(mins => %s)",
                [KEEP_MINUTES],
            )
            db.execute(
                """INSERT INTO dashboard_results (item_id, key, result)
                   SELECT id, %s, %s FROM items WHERE id = %s
                   ON CONFLICT (item_id, key) DO UPDATE SET result = excluded.result, saved_at = now()""",
                [key, Jsonb(result), item_id],
            )
    return result | {"saved_at": datetime.now(UTC)}


def _failed(error: str) -> dict:
    return {"status": "failed", "error": error, "columns": [], "rows": [], "more": False, "saved_at": None}


def _saved(state, item_id: int, key: str) -> dict | None:
    with state.pool.connection() as db:
        found = db.execute(
            """SELECT result, saved_at FROM dashboard_results
               WHERE item_id = %s AND key = %s AND saved_at > now() - make_interval(mins => %s)""",
            [item_id, key, KEEP_MINUTES],
        ).fetchone()
    return found and found["result"] | {"saved_at": found["saved_at"]}
