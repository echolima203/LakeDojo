"""Passes on what browsers ask to the apps that people opened.

An app is written by one person and used by others, so its page must not act in LakeDojo as
the person who looks at it. Therefore
- every answer has a sandbox, so for the browser the app is another site, without LakeDojo's cookie,
- the address has a ticket for one person, one app and one sign-in, instead of a cookie,
- cookies never reach the app, and the app can't set any.
"""

import asyncio
import contextlib
import logging
import secrets
import stat
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import httpx2
import websockets
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from .api import COOKIE
from .app_box import AppError
from .security import hash_token
from .web_access import page_sources

router = APIRouter()

CHECK_SECONDS = 15
"""How long someone can go on after losing access."""
TICKET_SECONDS = 24 * 3600
METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
TIMEOUT = httpx2.Timeout(10, read=300)

POLICY = (
    "sandbox allow-scripts allow-forms allow-modals allow-downloads allow-popups "
    "allow-popups-to-escape-sandbox; "
    # The page may do what it likes with itself, but only talk to its own app.
    # An admin can allow other sites, which come after this. See web_access.page_sources.
    "frame-ancestors 'self'; form-action 'self'; "
    "default-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' data: blob:"
)
TO_APP = {
    "accept", "accept-encoding", "accept-language", "cache-control", "content-type", "if-modified-since",
    "if-none-match", "if-range", "range", "user-agent", "x-requested-with",
}  # fmt: skip
FROM_APP = {
    "accept-ranges", "cache-control", "content-disposition", "content-encoding", "content-language",
    "content-length", "content-range", "content-type", "etag", "last-modified", "location", "vary",
}  # fmt: skip

log = logging.getLogger("lakedojo")


@dataclass
class Ticket:
    app: int
    user: dict
    session: bytes
    sites: str
    """What its page may use besides the app itself."""
    until: float = field(default_factory=lambda: time.monotonic() + TICKET_SECONDS)
    checked: float = field(default_factory=time.monotonic)
    page: bool = False
    scripts: bool = False
    """What the browser has asked for."""


class Tickets:
    def __init__(self) -> None:
        self.known: dict[str, Ticket] = {}
        self.connected: Counter[int] = Counter()
        """How many pages have a connection open with each app."""

    def new(self, app: int, user: dict, cookies: dict, sites: str) -> str:
        now = time.monotonic()
        for name in [name for name, one in list(self.known.items()) if one.until < now]:
            self.known.pop(name, None)
        name = secrets.token_urlsafe(24)
        self.known[name] = Ticket(app, user, hash_token(cookies[COOKIE]), sites)
        return name

    def forget(self, app: int) -> None:
        for name in [name for name, one in list(self.known.items()) if one.app == app]:
            self.known.pop(name, None)

    async def check(self, state, name: str) -> Ticket | None:
        ticket = self.known.get(name)
        if not ticket or ticket.until < time.monotonic():
            return None
        if time.monotonic() - ticket.checked > CHECK_SECONDS:
            if not await run_in_threadpool(self._still_allowed, state, ticket):
                self.known.pop(name, None)
                return None
            ticket.checked = time.monotonic()
        return ticket

    def _still_allowed(self, state, ticket: Ticket) -> bool:
        with state.pool.connection() as db:
            ticket.sites = page_sources(db, ticket.app)
            return db.execute(
                """SELECT EXISTS (
                       SELECT FROM sessions s
                       JOIN users u ON u.id = s.user_id
                       JOIN items i ON i.id = %(app)s
                       JOIN deployments d ON d.item_id = i.id
                       LEFT JOIN item_access a ON a.item_id = i.id AND a.user_id = u.id
                       WHERE s.token_hash = %(session)s AND s.expires_at > now() AND u.active
                           AND role_in(i.workspace_id, u.id) IS NOT NULL
                           AND (i.owner_id = u.id OR i.everyone IS NOT NULL OR a.level IS NOT NULL)
                   ) AS allowed""",
                {"app": ticket.app, "session": ticket.session},
            ).fetchone()["allowed"]


def door(state, app: int) -> str:
    """The socket of the app. Not a link that the app made to something else."""
    path = state.app_box.door(app)
    if not stat.S_ISSOCK(Path(path).lstat().st_mode):
        raise FileNotFoundError(path)
    return path


def address(scope: dict, ticket: str) -> str:
    """What comes after the ticket, exactly as the browser wrote it."""
    path = scope.get("raw_path", scope["path"].encode()).decode("latin-1").partition("?")[0]
    rest = path.removeprefix(f"/app/{ticket}") or "/"
    query = scope["query_string"].decode("latin-1")
    return f"{rest}?{query}" if query else rest


def about_person(user: dict) -> dict[str, str]:
    """Databricks uses the same names, so apps can move."""
    return {
        "x-forwarded-email": quote(user["email"], safe="@+"),
        "x-forwarded-preferred-username": quote(user["name"], safe=" "),
    }


def closed(request: Request, response: Response, sites: str = "") -> Response:
    headers = response.headers
    headers["Content-Security-Policy"] = f"{POLICY} {sites}".strip()
    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "no-referrer"
    if origin := request.headers.get("origin"):
        # The sandbox makes the app's own page another site for its own files. The ticket is what counts.
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Access-Control-Expose-Headers"] = "*"
        headers.add_vary_header("Origin")
    return response


@router.api_route("/app/{ticket}", methods=["GET"], include_in_schema=False)
def without_slash(ticket: str):
    return RedirectResponse(f"/app/{quote(ticket, safe='')}/")


@router.api_route("/app/{ticket}/{path:path}", methods=METHODS, include_in_schema=False)
async def pass_on(ticket: str, path: str, request: Request):
    state = request.app.state
    if request.method == "OPTIONS" and (wanted := request.headers.get("access-control-request-method")):
        reply = Response(status_code=204)
        reply.headers["Access-Control-Allow-Methods"] = wanted
        reply.headers["Access-Control-Allow-Headers"] = request.headers.get(
            "access-control-request-headers", ""
        )
        return closed(request, reply)
    if state.backups.closed_for_restore or not (known := await state.apps.tickets.check(state, ticket)):
        return closed(request, JSONResponse({"detail": "Open this app again from LakeDojo."}, 403))
    state.apps.used[known.app] = time.monotonic()
    known.page = known.page or not path
    if request.headers.get("sec-fetch-dest") == "script" or path.endswith((".js", ".mjs")):
        known.scripts = True
    body = await request.body()
    headers = [(name, value) for name, value in request.headers.items() if name in TO_APP]
    headers += [("host", request.headers.get("host", "app")), *about_person(known.user).items()]
    for attempt in (1, 2):
        client = None
        try:
            client = httpx2.AsyncClient(
                transport=httpx2.AsyncHTTPTransport(uds=door(state, known.app)), timeout=TIMEOUT
            )
            asked = client.build_request(
                request.method, f"http://app{address(request.scope, ticket)}", headers=headers, content=body
            )
            reply = await client.send(asked, stream=True)
            break
        except (OSError, httpx2.ConnectError):
            # It stopped because nobody used it, or because of a mistake.
            if client:
                await client.aclose()
            try:
                if attempt == 2:
                    raise AppError("The app does not answer.")
                await run_in_threadpool(state.apps.start, known.app)
            except AppError as problem:
                return closed(request, JSONResponse({"detail": str(problem)}, 503))
        except httpx2.HTTPError:
            await client.aclose()
            return closed(request, JSONResponse({"detail": "The app did not finish its answer."}, 502))

    async def end() -> None:
        await reply.aclose()
        await client.aclose()

    async def parts():
        with contextlib.suppress(httpx2.HTTPError):
            async for part in reply.aiter_raw():
                yield part

    response = StreamingResponse(parts(), reply.status_code, background=BackgroundTask(end))
    for name, value in reply.headers.multi_items():
        name = name.lower()
        if name == "location":
            value = f"/app/{ticket}{value}" if value.startswith("/") and value[1:2] not in "/\\" else value
        if name in FROM_APP:
            response.headers.append(name, value)
    return closed(request, response, known.sites)


@router.websocket("/app/{ticket}/{path:path}")
async def connect(ticket: str, path: str, page: WebSocket):
    state = page.app.state
    if state.backups.closed_for_restore or not (known := await state.apps.tickets.check(state, ticket)):
        return await page.close(1008)
    try:
        app = await websockets.unix_connect(
            door(state, known.app),
            f"ws://app{address(page.scope, ticket)}",
            subprotocols=page.scope.get("subprotocols") or None,
            additional_headers=about_person(known.user),
            compression=None,
            max_size=2**26,
            open_timeout=20,
            user_agent_header=page.headers.get("user-agent"),
        )
    except (OSError, websockets.WebSocketException):
        return await page.close(1011)
    tickets = state.apps.tickets
    tickets.connected[known.app] += 1
    try:
        await page.accept(app.subprotocol)
        tasks = [
            asyncio.create_task(_from_page(page, app)),
            asyncio.create_task(_from_app(page, app)),
            asyncio.create_task(_while_allowed(state, ticket)),
        ]
        done, others = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in others:
            task.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        for task in done:
            if (problem := task.exception()) and not isinstance(problem, (WebSocketDisconnect, RuntimeError)):
                log.warning("The connection with an app ended: %r", problem)
    finally:
        tickets.connected[known.app] -= 1
        state.apps.used[known.app] = time.monotonic()
        await app.close()
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await page.close()


async def _from_page(page: WebSocket, app) -> None:
    while True:
        message = await page.receive()
        if message["type"] == "websocket.disconnect":
            return
        data = message.get("bytes")
        await app.send(data if data is not None else message["text"])


async def _from_app(page: WebSocket, app) -> None:
    async for message in app:
        await (page.send_bytes(message) if isinstance(message, bytes) else page.send_text(message))


async def _while_allowed(state, ticket: str) -> None:
    while await state.apps.tickets.check(state, ticket):
        await asyncio.sleep(CHECK_SECONDS)
