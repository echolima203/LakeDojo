"""The LakeDojo web server."""

import contextlib
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (
    ai_models,
    ai_query,
    alerts,
    api,
    app_box,
    app_proxy,
    apps,
    backups,
    catalog,
    connections,
    costs,
    dashboard_mail,
    dashboards,
    git_folders,
    item_versions,
    jobs,
    metrics,
    notebooks,
    notices,
    packages,
    presentations,
    programs,
    query_log,
    samples,
    search,
    shifu,
    shifu_feedback,
    shifu_files,
    shifu_memory,
    shifu_skills,
    shifu_test,
    sso,
    status,
    table_changes,
    table_history,
    trash,
    web_access,
    workspace,
    workspaces,
)
from .db import migrate, open_pool
from .lake import Lake
from .python_cells import PythonCells, PythonUnavailable
from .runner import Runner
from .security import BodyLimit, LoginThrottle
from .uploads import Uploads
from .vault import Vault

WEB = Path(os.environ.get("LAKEDOJO_WEB_DIR", "web"))

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; "
        # This is the hash of nothing. Plotly makes an empty style element, and then adds its rules in code.
        "style-src 'self' 'sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU='"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}
# The addresses that take a file.
FILES = re.compile(r"/api/(uploads|shifu/files|backups/upload|schemas/[^/]+/files)")


def start(state) -> None:
    """Everything that works with the database. After a restore this runs again."""
    state.pool = open_pool()
    state.throttle = LoginThrottle()
    state.sso_flows = sso.Flows()
    state.lake = Lake()
    state.lake.add_functions = ai_query.add_to
    state.ai = ai_query.Desk(state)
    state.vault = Vault()
    state.runner = Runner(state.lake)
    state.table_lists = connections.TableLists()
    state.python = PythonCells()
    state.downloads = packages.Downloads()
    state.cell_runs = notebooks.CellRuns(state)
    state.answers = shifu.Answers(state)
    state.uploads = Uploads()
    state.app_box = app_box.AppBox()
    state.web_door = web_access.WebDoor(state)
    state.app_web_door = web_access.WebDoor(state, "apps")
    migrate(state.pool)
    shifu.lock_old_key(state)
    with state.pool.connection() as db:
        db.execute(
            "UPDATE runs SET status = 'failed', error = 'LakeDojo was restarted.' WHERE status = 'running'"
        )
        db.execute("UPDATE query_log SET status = 'failed' WHERE status = 'running'")
        db.execute(
            """UPDATE shifu_tests SET status = 'failed', error = 'LakeDojo was restarted.', ended_at = now()
               WHERE status = 'running'"""
        )
        db.execute("UPDATE questions SET status = 'failed' WHERE status = 'running'")
    state.notices = notices.Notices(state)
    state.shifu_tests = shifu_test.ShifuTests(state)
    state.jobs = jobs.Jobs(state)
    state.jobs.open()
    state.alerts = alerts.Alerts(state)
    state.alerts.open()
    state.dashboard_mails = dashboard_mail.DashboardMails(state)
    state.dashboard_mails.open()
    state.tidying = table_history.Tidying(state)
    state.tidying.open()
    state.apps = apps.Apps(state)
    state.apps.open()
    state.web_door.open()
    state.app_web_door.open()


def stop(state) -> None:
    state.web_door.close()
    state.app_web_door.close()
    state.apps.close()
    state.alerts.close()
    state.dashboard_mails.close()
    state.tidying.close()
    state.jobs.close()
    state.uploads.close()
    state.pool.close()


def stop_everything(state) -> None:
    """Also what people are running, because a restore replaces what it works with."""
    state.apps.close()
    state.alerts.close()
    state.dashboard_mails.close()
    state.tidying.close()
    state.jobs.close()
    state.shifu_tests.stop()
    state.answers.close()
    state.cell_runs.close()
    state.runner.close()
    try:
        # A person can have another number afterwards, and must not find someone else's variables.
        state.python.stop_all()
    except PythonUnavailable:
        pass  # Then nothing is running there.
    with contextlib.suppress(app_box.AppError):
        state.app_box.stop_all()
    stop(state)


@asynccontextmanager
async def lifespan(app: FastAPI):
    state = app.state
    start(state)
    state.backups = backups.Backups(state, lambda: stop_everything(state), lambda: start(state))
    state.backups.open()
    yield
    state.backups.close()
    stop(state)


app = FastAPI(title="LakeDojo", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.url.path.startswith("/app/"):
        return await call_next(request)  # app_proxy.py looks after these
    origin = request.headers.get("origin")
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and origin
        and urlsplit(origin).netloc != request.headers.get("host")
    ):
        return JSONResponse({"detail": "This request came from another site."}, 403)
    path = request.url.path
    if app.state.backups.closed_for_restore and path.startswith("/api/") and path != "/api/backups/progress":
        return JSONResponse({"detail": backups.CLOSED}, 503)
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(BodyLimit, files=FILES)
app.include_router(api.router)
app.include_router(sso.router)
app.include_router(catalog.router)
app.include_router(connections.router)
app.include_router(workspace.router)
app.include_router(workspaces.router)
app.include_router(item_versions.router)
app.include_router(git_folders.router)
app.include_router(notebooks.router)
app.include_router(packages.router)
app.include_router(web_access.router)
app.include_router(ai_models.router)
app.include_router(backups.router)
app.include_router(dashboards.router)
app.include_router(jobs.router)
app.include_router(alerts.router)
app.include_router(dashboard_mail.router)
app.include_router(notices.router)
app.include_router(shifu_feedback.router)
app.include_router(shifu_test.router)
app.include_router(shifu.router)
app.include_router(shifu_files.router)
app.include_router(shifu_skills.router)
app.include_router(shifu_memory.router)
app.include_router(metrics.router)
app.include_router(presentations.router)
app.include_router(table_changes.router)
app.include_router(table_history.router)
app.include_router(trash.router)
app.include_router(search.router)
app.include_router(costs.router)
app.include_router(status.router)
app.include_router(query_log.router)
app.include_router(programs.router)
app.include_router(samples.router)
app.include_router(apps.router)
app.include_router(app_proxy.router)


@app.get("/healthz")
def healthz(request: Request):
    if request.app.state.backups.closed_for_restore:
        return {"ok": True}
    with request.app.state.pool.connection(timeout=3) as con:
        con.execute("SELECT 1")
    return {"ok": True}


if WEB.is_dir():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"))
    app.mount("/brand", StaticFiles(directory=WEB / "brand"))

    @app.get("/{path:path}")
    def page(path: str):
        """Every other address opens the app, which shows the right page itself."""
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Not found")
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})
