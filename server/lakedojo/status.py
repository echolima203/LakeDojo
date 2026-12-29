"""For admins: whether every part of LakeDojo works, and what takes its time and memory now.

It says whose a query, job, notebook or app is, but not what is in it. Those can be private.
"""

import platform
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import duckdb
from fastapi import APIRouter, HTTPException, Request

from .api import Admin, SignedIn
from .lake import LakeError
from .python_cells import PythonUnavailable
from .runner import MAX_RUNNING

router = APIRouter(prefix="/api/status-page")

WAIT_SECONDS = 3
LITTLE_SPACE = 5 * 2**30


def _database(state) -> dict:
    with state.pool.connection(timeout=WAIT_SECONDS) as db:
        row = db.execute(
            """SELECT current_setting('server_version') AS version,
                   pg_database_size(current_database()) AS size"""
        ).fetchone()
    return {"version": f"PostgreSQL {row['version'].split()[0]}", "size": row["size"]}


def _storage(state) -> dict:
    return {"schemas": len(state.lake.schemas())}


CHECKS: dict[str, Callable] = {
    "database": _database,
    "storage": _storage,
    "notebooks": lambda state: state.python.overview(),
    "apps": lambda state: state.app_box.overview(),
}


def _look(state) -> dict[str, dict]:
    """Asks every part at the same time. One that is stuck doesn't keep the page waiting."""
    pool = ThreadPoolExecutor(len(CHECKS))
    until = time.monotonic() + WAIT_SECONDS
    waiting = {name: pool.submit(check, state) for name, check in CHECKS.items()}
    parts = {}
    for name, answer in waiting.items():
        try:
            parts[name] = {"ok": True, **answer.result(max(0, until - time.monotonic()))}
        except TimeoutError:
            parts[name] = {"ok": False, "problem": f"No answer within {WAIT_SECONDS} seconds."}
        except (LakeError, PythonUnavailable) as problem:
            advice = "`docker compose up -d` starts what is not running."
            text = str(problem).replace("Ask an admin to check it.", advice)
            parts[name] = {"ok": False, "problem": text}
        except Exception as problem:
            parts[name] = {"ok": False, "problem": str(problem).split("\n")[0][:300]}
    pool.shutdown(wait=False, cancel_futures=True)
    return parts


@router.get("")
def show_status(_: Admin, request: Request):
    state = request.app.state
    parts = _look(state)
    queries = state.runner.running()
    disk = shutil.disk_usage("/")
    backups = state.backups.all() if state.backups.usable() else []
    running = [
        *({"kind": "query", **query} for query in queries),
        *({"kind": "job", **job} for job in state.jobs.running()),
        *(
            {"kind": "notebook", "id": f"{one['user']}-{one['notebook']}", **one}
            for one in parts["notebooks"].pop("running", [])
        ),
        *({"kind": "app", "id": str(one["app"]), **one} for one in parts["apps"].pop("running", [])),
    ]
    with state.pool.connection() as db:
        names = {row["id"]: row["name"] for row in db.execute("SELECT id, name FROM users")}
        owners = {
            row["id"]: row["owner_id"]
            for row in db.execute(
                "SELECT id, owner_id FROM items WHERE id = ANY(%s)",
                [[one["app"] for one in running if one["kind"] == "app"]],
            )
        }
    return {
        "parts": parts
        | {
            "engine": {
                "ok": True,
                "version": f"DuckDB {duckdb.__version__}",
                "busy": sum(not query["for_job"] for query in queries),
                "most": MAX_RUNNING,
            },
            "disk": {
                "ok": disk.free > LITTLE_SPACE,
                "free": disk.free,
                "total": disk.total,
                # Docker Desktop has a disk of its own that can promise more than the computer has.
                "virtual": "linuxkit" in platform.release(),
            },
        },
        "backup": next((one["made_at"] for one in backups if not one["problem"]), None),
        "running": [
            {
                "kind": one["kind"],
                "id": str(one["id"]),
                "person": names.get(owners.get(one["app"]) if one["kind"] == "app" else one["user"]),
                "seconds": one["seconds"],
                "language": one.get("language"),
                "busy": one.get("busy"),
                "for_job": one.get("for_job", False),
                "memory": one.get("memory"),
            }
            for one in sorted(running, key=lambda one: -one["seconds"])
        ],
    }


@router.delete("/{kind}/{which}", status_code=204)
def stop(kind: str, which: str, user: SignedIn, request: Request):
    if user["role"] != "admin":
        raise HTTPException(403, "This needs the admin role.")
    state = request.app.state
    gone = HTTPException(404, "This has ended already.")
    try:
        if kind == "query":
            if not state.runner.stop_for_admin(uuid.UUID(which)):
                raise gone
        elif kind == "job":
            if uuid.UUID(which) not in {job["id"] for job in state.jobs.running()}:
                raise gone
            threading.Thread(target=state.jobs.stop, args=[uuid.UUID(which)], daemon=True).start()
        elif kind == "notebook" and (parts := re.fullmatch(r"(\d{1,18})-(\d{1,18})", which)):
            state.python.stop(int(parts[1]), int(parts[2]))
        elif kind == "app" and re.fullmatch(r"\d{1,18}", which):
            state.app_box.stop(int(which))
        else:
            raise gone
    except ValueError:
        raise gone from None
    except (LakeError, PythonUnavailable) as problem:
        raise HTTPException(503, str(problem)) from None
