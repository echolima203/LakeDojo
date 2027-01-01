"""Apps: small programs that people open in LakeDojo, made with Streamlit or with an own web page.

An app is saved like a notebook, so it can be shared, put in folders and kept in Git. People use
the version that was deployed last. It runs in a container without a network (notebooks/apps.py),
starts when someone opens it, and stops when nobody uses it for a while.
"""

import contextlib
import logging
import os
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Literal

import psycopg
from fastapi import APIRouter, HTTPException, Request
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from . import packages, samples
from .api import Db, SignedIn, User, who
from .app_box import AppError
from .app_content import AppContent, AppFile
from .app_proxy import Tickets
from .app_tables import AppTables, key_for
from .catalog import find_schema
from .web_access import page_sources, read_settings
from .workspace import NewItem, Title, create_item, find_item

router = APIRouter(prefix="/api/apps")

IDLE_MINUTES = float(os.environ.get("LAKEDOJO_APP_IDLE_MINUTES", "30"))

log = logging.getLogger("lakedojo")

DEPLOYED = """
    SELECT d.item_id, d.number, d.deployed_at, u.name AS deployed_by, u.active,
        d.content <> i.content AS changed
    FROM deployments d JOIN items i ON i.id = d.item_id JOIN users u ON u.id = d.user_id"""


class Apps:
    """Starts and stops apps, and knows who has one open."""

    def __init__(self, state) -> None:
        self.state, self.box = state, state.app_box
        self.tables, self.tickets = AppTables(state), Tickets()
        self.locks: dict[int, threading.Lock] = defaultdict(threading.Lock)
        self.used: dict[int, float] = {}
        self.done = threading.Event()

    def open(self) -> None:
        self.tables.open()
        try:
            self._tidy()
        except AppError:
            log.warning("The service that runs apps is not there, so apps can't be opened.")
        threading.Thread(target=self._stop_idle, daemon=True, name="idle-apps").start()

    def close(self) -> None:
        self.done.set()
        self.tables.close()

    def _tidy(self) -> None:
        """Forgets what apps kept that were deleted while the other service was away."""
        with self.state.pool.connection() as db:
            known = {row["id"] for row in db.execute("SELECT id FROM items WHERE kind = 'app'")}
        for app in set(self.box.about()["kept"]) - known:
            self.box.remove(app)

    def _stop_idle(self) -> None:
        while not self.done.wait(min(60, IDLE_MINUTES * 60)):
            with contextlib.suppress(AppError):
                for app in self.box.about()["running"]:
                    # After a restart of this server nobody knows when it was used.
                    last = self.used.setdefault(app, time.monotonic())
                    if not self.tickets.connected[app] and time.monotonic() - last > IDLE_MINUTES * 60:
                        self.box.stop(app)

    def start(self, app: int) -> None:
        """Starts the version that was deployed, if it doesn't run yet."""
        with self.locks[app]:
            self._start(app)

    def _start(self, app: int) -> None:
        self.used[app] = time.monotonic()
        with self.state.pool.connection() as db:
            row = db.execute(
                "SELECT number, content, packages FROM deployments WHERE item_id = %s", [app]
            ).fetchone()
        if not row:
            raise AppError("This app is not deployed.")
        content = AppContent.model_validate_json(row["content"])
        wheels = [packages.Package(**one) for one in row["packages"]]
        ask = (
            app,
            {file.name: file.text for file in content.files},
            content.streamlit,
            [wheel.file for wheel in wheels],
            key_for(self.state, app, row["number"]),
        )
        for _ in range(4):
            needs = self.box.start(*ask)
            if not needs:
                return
            if needs == "full":
                self._make_room()
                continue
            try:
                self.box.install(app, list(self.state.downloads.get(wheels, lambda: False)))
            except packages.PackageError as problem:
                raise AppError(str(problem)) from None
        raise AppError("The app could not be started. Try again.")

    def _make_room(self) -> None:
        """Stops the app that nobody has open and that was used the longest ago."""
        running = self.box.about()["running"]
        unused = [app for app in running if not self.tickets.connected[app]]
        if not unused:
            raise AppError(
                f"{len(running)} other apps are in use, which is the most at once. Try again later."
            )
        self.box.stop(min(unused, key=lambda app: self.used.get(app, 0)))

    def stop(self, app: int) -> None:
        """Nobody can use it any more. What it keeps stays."""
        self.tickets.forget(app)
        with contextlib.suppress(AppError):
            self.box.stop(app)

    def deploy(self, app: int, user: dict, saved: str) -> None:
        with self.locks[app]:
            wanted = self._choose_packages(AppContent.model_validate_json(saved))
            new = {
                "app": app,
                "user": user["id"],
                "content": saved,
                "packages": Jsonb([package.model_dump() for package in wanted]),
            }
            with self.state.pool.connection() as db:
                old = db.execute("SELECT * FROM deployments WHERE item_id = %s FOR UPDATE", [app]).fetchone()
                db.execute(
                    """INSERT INTO deployments (item_id, user_id, content, packages)
                       VALUES (%(app)s, %(user)s, %(content)s, %(packages)s)
                       ON CONFLICT (item_id) DO UPDATE SET user_id = excluded.user_id,
                           packages = excluded.packages, content = excluded.content,
                           number = deployments.number + 1, deployed_at = now()""",
                    new,
                )
            self.state.app_web_door.forget(app)
            try:
                self.box.stop(app)
                self._start(app)
            except AppError as problem:
                self._go_back(app, old)
                before = "\n\nPeople still use the version from before." if old else ""
                raise AppError(f"{problem}{before}") from None

    def _go_back(self, app: int, old: dict | None) -> None:
        with self.state.pool.connection() as db:
            if not old:
                db.execute("DELETE FROM deployments WHERE item_id = %s", [app])
                return
            # With a new number, because the key of the old one may have been read.
            db.execute(
                """UPDATE deployments SET user_id = %(user_id)s, content = %(content)s,
                       packages = %(packages)s, deployed_at = %(deployed_at)s, number = number + 1
                   WHERE item_id = %(item_id)s""",
                {**old, "packages": Jsonb(old["packages"])},
            )

    def _choose_packages(self, content: AppContent) -> list[packages.Package]:
        wanted = read_requirements(content.text("requirements.txt") or "")
        if not wanted:
            return []
        with self.state.pool.connection() as db:
            packages.check_allowed(packages.read_settings(db), wanted)
        return packages.choose(wanted, False, self.box.about()["packages"], lambda: False)

    def forget(self, app: int) -> None:
        """The app was deleted."""
        self.state.app_web_door.forget(app)
        self.tickets.forget(app)
        with contextlib.suppress(AppError), self.locks[app]:
            self.box.remove(app)


def read_requirements(text: str) -> list[Requirement]:
    wanted = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.partition("#")[0].strip()
        if not line:
            continue
        try:
            one = Requirement(line)
        except InvalidRequirement:
            one = None
        if not one or one.url or one.marker:
            raise packages.PackageError(
                f"requirements.txt, line {number}: “{line}” is not the name of a package. Packages can only "
                "come from PyPI, by name, such as plotly or plotly==7.3.0."
            )
        wanted[canonicalize_name(one.name)] = one
    return list(wanted.values())


def about(db: psycopg.Connection, app: int) -> dict | None:
    return db.execute(f"{DEPLOYED} WHERE d.item_id = %s", [app]).fetchone()


@router.get("")
def list_deployed(user: User, db: Db):
    """The apps that are deployed. Which ones the person can see is known from /items."""
    rows = db.execute(DEPLOYED).fetchall()
    seen = {item["id"] for item in db.execute(VISIBLE, who(user)).fetchall()}
    return [row for row in rows if row["item_id"] in seen]


VISIBLE = """
    SELECT i.id FROM items i LEFT JOIN item_access a ON a.item_id = i.id AND a.user_id = %(user)s
    WHERE i.kind = 'app' AND i.workspace_id = %(workspace)s AND i.deleted_at IS NULL
        AND (i.owner_id = %(user)s OR i.everyone IS NOT NULL OR a.level IS NOT NULL)"""


EXAMPLES = Path(__file__).parent / "examples"
TEMPLATES = {
    "streamlit": {"app.py": "start.py"},
    "page": {name: f"page/{name}" for name in ("index.html", "page.js", "style.css", "app.py")},
    "co2": {"app.py": "co2.py"},
}
CO2_COLUMNS = {"country", "iso_code", "year", "co2", "co2_per_capita"}


class NewApp(BaseModel):
    name: Title
    template: Literal[*TEMPLATES]
    folder_id: int | None = None


@router.post("/new", status_code=201)
def new_app(new: NewApp, user: SignedIn, request: Request):
    state = request.app.state
    if new.template == "co2":
        add_co2(state, user, request)
    files = [
        AppFile(name=name, text=(EXAMPLES / path).read_text())
        for name, path in TEMPLATES[new.template].items()
    ]
    content = AppContent(files=files).to_save()
    with state.pool.connection() as db:
        item = NewItem(kind="app", name=new.name, content=content, folder_id=new.folder_id)
        return create_item(item, user, db)


def add_co2(state, user: dict, request: Request) -> None:
    """The table that the example shows, when it isn't there yet."""
    home, name = samples.HOME, "co2"
    with state.pool.connection() as db:
        exists = db.execute("SELECT FROM schemas WHERE name = %s", [home]).fetchone() is not None
        if exists:
            find_schema(db, user, home, "read")
    if exists and name in state.lake.tables(home):
        if missing := CO2_COLUMNS - {column["name"] for column in state.lake.columns(home, name)}:
            raise HTTPException(
                422,
                f"This example needs the sample data, but {home}.{name} is another table: it has no "
                f"{', '.join(sorted(missing))}.",
            )
        return
    if user["role"] == "viewer":
        raise HTTPException(403, "This example needs a table that only an editor can add. Ask one to try it.")
    samples.add_sample(name, samples.Place(), user, request)


@router.get("/{app}")
def show(app: int, user: User, db: Db):
    find_item(db, user, app, "read", kind="app")
    return {"deployed": about(db, app), "web": read_settings(db, "apps")["allow"]}


class Deploy(BaseModel):
    version: int
    """What the person sees. Someone else can have changed it meanwhile."""


@router.post("/{app}/deploy")
def deploy(app: int, new: Deploy, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        item = find_item(db, user, app, "write", kind="app")
        if item["version"] != new.version:
            raise HTTPException(409, f"{item['updated_by']} changed this app after you opened it. Reload it.")
        saved = db.execute("SELECT content FROM items WHERE id = %s", [app]).fetchone()
    if not AppContent.model_validate_json(saved["content"]).can_start:
        raise HTTPException(422, "An app needs a file app.py, or a page index.html.")
    try:
        state.apps.deploy(app, user, saved["content"])
    except (AppError, packages.PackageError) as problem:
        raise HTTPException(422, str(problem)) from None
    with state.pool.connection() as db:
        return {"deployed": about(db, app)}


@router.delete("/{app}/deployment", status_code=204)
def take_offline(app: int, user: SignedIn, request: Request):
    """Nobody can open it any more. What it keeps stays."""
    state = request.app.state
    with state.pool.connection() as db:
        find_item(db, user, app, "write", kind="app")
        db.execute("DELETE FROM deployments WHERE item_id = %s", [app])
    state.apps.stop(app)


@router.post("/{app}/open")
def open_app(app: int, user: SignedIn, request: Request):
    """Starts it, and gives the address that shows it to this person only."""
    state = request.app.state
    with state.pool.connection() as db:
        item = find_item(db, user, app, "read", kind="app")
        found, sites = about(db, app), page_sources(db, app)
    if not found:
        raise HTTPException(409, "This app is not deployed yet.")
    try:
        state.apps.start(app)
    except AppError as problem:
        raise HTTPException(503, str(problem)) from None
    ticket = state.apps.tickets.new(app, user, request.cookies, sites)
    return {"address": f"/app/{ticket}/", "name": item["name"], "deployed": found}


@router.get("/{app}/blocked")
def is_blocked(app: int, ticket: str, user: User, db: Db, request: Request):
    """Whether the browser got the page of the app but never asked for its scripts. Some browsers block
    those, because the page is another site for them, and then it stays empty."""
    known = request.app.state.apps.tickets.known.get(ticket)
    if not known or (known.app, known.user["id"]) != (app, user["id"]):
        raise HTTPException(404, "Open this app again.")
    row = db.execute("SELECT content FROM deployments WHERE item_id = %s", [app]).fetchone()
    return {
        "blocked": bool(row)
        and known.page
        and not known.scripts
        and AppContent.model_validate_json(row["content"]).needs_scripts
    }


@router.delete("/{app}/stored", status_code=204)
def clear_stored(app: int, user: SignedIn, request: Request):
    """Removes what the app stores, for example when it is full. It starts empty the next time."""
    state = request.app.state
    with state.pool.connection() as db:
        find_item(db, user, app, "write", kind="app")
    try:
        state.app_box.clear(app)
    except AppError as problem:
        raise HTTPException(503, str(problem)) from None


@router.get("/{app}/log")
def show_log(app: int, user: SignedIn, request: Request):
    """What the app printed, how much it stores, and the sites that it may not call. The log can be
    data, so only for people who may change the app."""
    state = request.app.state
    with state.pool.connection() as db:
        find_item(db, user, app, "write", kind="app")
    try:
        return {**state.app_box.log(app), "blocked": state.app_web_door.still_blocked(app)}
    except AppError as problem:
        raise HTTPException(503, str(problem)) from None
