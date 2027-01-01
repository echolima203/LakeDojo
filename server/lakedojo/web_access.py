"""Lets Python in notebooks and apps call web addresses, as far as an admin allows it.

Notebooks and apps have no network. What they ask of the web comes through a socket to this server, which
works as a proxy: it checks the name of the site and passes the bytes on. With https it can't read
them. Whatever an admin allows, addresses that are not on the public internet stay closed, because
LakeDojo's own services and the rest of a company's network are there.
"""

import contextlib
import ipaddress
import json
import logging
import os
import re
import selectors
import socket
import socketserver
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from psycopg import Connection
from pydantic import BaseModel, Field

from .api import Admin, Db
from .app_content import AppContent

router = APIRouter(prefix="/api/web-access")

MAX_HEAD = 64 * 1024
CONNECT_SECONDS = 15
IDLE_SECONDS = 300
AT_ONCE = 32
"""How many calls of one person, or of one app, go on at the same time."""
MAX_BLOCKED = 5
AI_CALL = "POST http://ai.lakedojo/ask "
"""ai_query in notebooks/lakedojo_notebook.py comes the same way, but it goes no further than here."""
NAME = re.compile(r"(\*\.)?([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z][a-z0-9-]{1,62}")
"""No ending of a site begins with a digit, so this leaves out bare IP addresses."""
# Public by its number, but inside Azure it answers questions about the machine.
CLOSED = {ipaddress.ip_address("168.63.129.16")}
NAT64 = ipaddress.ip_network("64:ff9b::/96")
Kind = Literal["notebooks", "apps"]
COLUMNS = {"notebooks": "allow, listed", "apps": "apps_allow AS allow, apps_listed AS listed"}
OFF = {
    "notebooks": "An admin has turned off web addresses for notebooks.",
    "apps": "An admin has turned off web addresses for apps.",
}

SWITCHED_OFF = "This app has no internet access. Turn on Internet access above its files and deploy it again."

log = logging.getLogger("lakedojo")


class Refused(Exception):
    """A problem to show to the person."""


def site_name(text: str) -> str:
    """The name of a site, also from a whole address that someone pasted."""
    text = text.strip().lower()
    name = (urlsplit(text if "://" in text else f"//{text}").hostname or "").rstrip(".")
    with contextlib.suppress(UnicodeError):
        name = name.encode("idna").decode() if not name.isascii() else name
    if len(name) > 253 or not NAME.fullmatch(name):
        example = "api.example.com, or *.example.com for everything under it"
        raise HTTPException(422, f"“{text[:100]}” is not the name of a site. Write it as {example}.")
    return name


Site = Annotated[str, Field(max_length=2000)]


class WebSettings(BaseModel):
    allow: Literal["all", "listed", "none"]
    listed: list[Site] = Field([], max_length=500)


class NewSite(BaseModel):
    site: Site


def read_settings(db: Connection, kind: Kind = "notebooks") -> dict:
    return db.execute(f"SELECT {COLUMNS[kind]} FROM web_access").fetchone()


@router.get("/settings")
def show_settings(_: Admin, db: Db, kind: Kind = "notebooks"):
    return read_settings(db, kind)


@router.put("/settings")
def change_settings(new: WebSettings, _: Admin, db: Db, kind: Kind = "notebooks"):
    before = "apps_" if kind == "apps" else ""
    return db.execute(
        f"UPDATE web_access SET {before}allow = %s, {before}listed = %s RETURNING {COLUMNS[kind]}",
        [new.allow, sorted({site_name(one) for one in new.listed})],
    ).fetchone()


@router.post("/sites")
def allow_site(new: NewSite, _: Admin, db: Db, kind: Kind = "notebooks"):
    """Adds one site to the list, from the message under a cell or in the log of an app."""
    before = "apps_" if kind == "apps" else ""
    settings = db.execute(
        f"""UPDATE web_access
            SET {before}listed = ARRAY(SELECT DISTINCT unnest({before}listed || %s::text) ORDER BY 1)
            WHERE {before}allow <> 'none' RETURNING {COLUMNS[kind]}""",
        [site_name(new.site)],
    ).fetchone()
    if not settings:
        raise HTTPException(409, f"{OFF[kind]} Change that on the page “Packages and web”.")
    return settings


def read_for_app(db: Connection, app: int) -> dict:
    """What one app may use: nothing, unless it was deployed with internet access."""
    row = db.execute("SELECT content FROM deployments WHERE item_id = %s", [app]).fetchone()
    if not row or not AppContent.model_validate_json(row["content"]).internet:
        return {"allow": "off", "listed": []}
    return read_settings(db, "apps")


def page_sources(db: Connection, app: int) -> str:
    """The sites that the page of an app may use in the browser, for its Content-Security-Policy. Only
    with encryption, and without a port, because the names say nothing about other ports."""
    settings = read_for_app(db, app)
    if settings["allow"] in ("off", "none"):
        return ""
    if settings["allow"] == "all":
        return "https: wss:"
    return " ".join(f"https://{site} wss://{site}" for site in settings["listed"])


def apps_for_shifu(db: Connection) -> str:
    switch = "Each app needs its switch “Internet access” for that, which the person finds above its files."
    settings = read_settings(db, "apps")
    if settings["allow"] == "none":
        return f"{OFF['apps']} So neither an app nor its page can use anything from the web."
    if settings["allow"] == "all":
        return "Apps, and their pages in the browser, can use every public web address. " + switch
    names = ", ".join(settings["listed"]) or "none yet"
    return (
        f"Apps, and their pages in the browser, can only use the sites that are allowed for apps: {names}. "
        "For another site, say that an admin has to allow it for apps on the page “Packages and web”. "
        + switch
    )


def for_shifu(db: Connection) -> str:
    settings = read_settings(db)
    if settings["allow"] == "none":
        return f"{OFF['notebooks']} So Python in a notebook can't call any web address."
    if settings["allow"] == "all":
        return "Python in a notebook can call every public web address."
    names = ", ".join(settings["listed"]) or "none yet"
    return (
        f"Python in a notebook can only call the sites that an admin allowed: {names}. For another site, "
        "write the cell all the same, and say that an admin has to allow that site once: when the cell "
        "has run, there is a button for it under the cell."
    )


def is_listed(name: str, listed: list[str]) -> bool:
    return any(name == site or (site.startswith("*.") and name.endswith(site[1:])) for site in listed)


def may_use(settings: dict, name: str) -> bool:
    return settings["allow"] == "all" or (
        settings["allow"] == "listed" and is_listed(name, settings["listed"])
    )


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6:
        inside = ip.ipv4_mapped or ip.sixtofour
        if ip in NAT64:
            inside = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inside:
            ip = inside
    return ip.is_global and not ip.is_multicast and ip not in CLOSED


def connect(name: str, port: int) -> socket.socket:
    """Looks the name up once and uses that answer, so that it can't change after the check."""
    if port not in (80, 443) and port < 1024:
        raise Refused(f"LakeDojo doesn't pass on calls to port {port}.")
    try:
        found = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Refused(f"There is no site called {name}.") from None
    if not all(is_public(where[0]) for *_, where in found):
        raise Refused(f"{name} is not on the public internet. Private networks stay closed.")
    for family, kind, protocol, _, where in found[:4]:
        there = socket.socket(family, kind, protocol)
        there.settimeout(CONNECT_SECONDS)
        try:
            there.connect(where)
            return there
        except OSError:
            there.close()
    raise Refused(f"{name} does not answer.")


def read_target(line: str) -> tuple[str, str, int, str]:
    """The method, site, port and path of a request to a proxy."""
    method, target, _ = line.split(" ")
    url = urlsplit(f"//{target}" if method == "CONNECT" else target)
    if method != "CONNECT" and url.scheme != "http" or not url.hostname:
        raise ValueError(line)
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    return method, url.hostname.lower().rstrip("."), url.port or (443 if method == "CONNECT" else 80), path


class WebDoor:
    """Where the calls of notebooks come in, or those of apps. Each has its own container and socket."""

    def __init__(self, state, kind: Kind = "notebooks") -> None:
        self.state, self.kind = state, kind
        place = state.app_box.place if kind == "apps" else Path(state.python.path).parent
        self.folder = place / "web"
        self.blocked: dict[tuple[int, ...], dict[str, None]] = {}
        """The sites that were asked for in vain, for each person and notebook, or for each app."""
        self.busy: Counter[int] = Counter()
        self.lock = threading.Lock()
        self.server: socketserver.ThreadingUnixStreamServer | None = None

    def open(self) -> None:
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                with contextlib.suppress(OSError):
                    outer.answer(self.request)

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            request_queue_size = 64

        door = self.folder / "web.sock"
        try:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            door.unlink(missing_ok=True)
            self.server = Server(str(door), Handler)
        except OSError:
            log.warning("The service for %s is not there, so they can't call web addresses.", self.kind)
            return
        os.chmod(door, 0o600)
        threading.Thread(target=self.server.serve_forever, daemon=True, name=f"web-door-{self.kind}").start()

    def close(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def take_blocked(self, user: int, notebook: int) -> dict | None:
        """What to say under the cell that just ran."""
        with self.lock:
            sites = list(self.blocked.pop((user, notebook), {}))
        return {"type": "blocked", "sites": sites} if sites else None

    def still_blocked(self, app: int) -> list[str]:
        """The sites that an app asked for in vain, and that an admin has not allowed since."""
        with self.lock:
            sites = list(self.blocked.get((app,), {}))
        if not sites:
            return []
        with self.state.pool.connection() as db:
            settings = read_settings(db, self.kind)
        if settings["allow"] != "listed":
            return []
        return [site for site in sites if not is_listed(site, settings["listed"])]

    def forget(self, app: int) -> None:
        with self.lock:
            self.blocked.pop((app,), None)

    def answer(self, asked: socket.socket) -> None:
        """One call. The other service says in the first line who asks. The rest is for a proxy."""
        asked.settimeout(30)
        who, _, data = _read_until(asked, b"\n").partition(b"\n")
        person = json.loads(who)
        if self.kind == "apps":
            place = (int(person["app"]),)
        else:
            place = (int(person["user"]), int(person["notebook"]))
        user = place[0]
        data = _read_until(asked, b"\r\n\r\n", data)
        head, _, rest = data.partition(b"\r\n\r\n")
        with self.lock:
            full = self.busy[user] >= AT_ONCE
            if not full:
                self.busy[user] += 1
        if full:
            _refuse(asked, 429, f"At most {AT_ONCE} calls can go on at the same time.")
            return
        try:
            text = head.decode("latin-1")
            if self.kind == "notebooks" and text.startswith(AI_CALL):
                self.state.ai.from_python(asked, *place, text.split("\r\n")[1:], rest)
            else:
                self._pass_on(asked, place, text, rest)
        finally:
            with self.lock:
                self.busy[user] -= 1
                if not self.busy[user]:
                    del self.busy[user]

    def _pass_on(self, asked: socket.socket, place: tuple[int, ...], head: str, rest: bytes) -> None:
        first, *headers = head.split("\r\n")
        try:
            method, name, port, path = read_target(first)
        except ValueError:
            return _refuse(asked, 400, "LakeDojo does not understand this web address.")
        try:
            self._check(place, name)
            there = connect(name, port)
        except Refused as problem:
            return _refuse(asked, 403, str(problem))
        with there:
            if method == "CONNECT":
                asked.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                # One request for each connection, so that the next one is checked again.
                keep = [
                    line
                    for line in headers
                    if line.partition(":")[0].strip().lower()
                    not in ("connection", "proxy-connection", "proxy-authorization", "keep-alive")
                ]
                new = "\r\n".join([f"{method} {path} HTTP/1.1", *keep, "Connection: close", "", ""])
                there.sendall(new.encode("latin-1"))
            if rest:
                there.sendall(rest)
            _carry(asked, there)

    def _check(self, place: tuple[int, ...], name: str) -> None:
        with self.state.pool.connection() as db:
            settings = read_for_app(db, *place) if self.kind == "apps" else read_settings(db)
        if settings["allow"] == "off":
            raise Refused(SWITCHED_OFF)
        if settings["allow"] == "none":
            raise Refused(OFF[self.kind])
        if may_use(settings, name):
            return
        try:
            site = site_name(name)
        except HTTPException:
            raise Refused(
                f"LakeDojo blocked {name}. Only sites with a name, such as api.example.com, can be allowed."
            ) from None
        with self.lock:
            sites = self.blocked.setdefault(place, {})
            if len(sites) < MAX_BLOCKED:
                sites[site] = None
        raise Refused(f"LakeDojo blocked {name}. An admin has to allow this site first.")


def _read_until(asked: socket.socket, end: bytes, data: bytes = b"") -> bytes:
    until = time.monotonic() + 30
    while end not in data:
        part = asked.recv(65536) if len(data) < MAX_HEAD and time.monotonic() < until else b""
        if not part:
            raise ConnectionError
        data += part
    return data


def _refuse(asked: socket.socket, status: int, text: str) -> None:
    # Python's libraries show the first line, so the reason is there too. It can only have plain letters.
    reason = text.encode("ascii", "replace").decode()
    body = text.encode()
    head = f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/plain; charset=utf-8\r\n"
    asked.sendall(f"{head}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)


def _carry(one: socket.socket, other: socket.socket) -> None:
    """Passes bytes on both ways, until both sides are done or nothing happens for a while."""
    for side in (one, other):
        side.settimeout(IDLE_SECONDS)
    with selectors.DefaultSelector() as ready:
        ready.register(one, selectors.EVENT_READ, other)
        ready.register(other, selectors.EVENT_READ, one)
        while ready.get_map():
            events = ready.select(IDLE_SECONDS)
            if not events:
                return
            for key, _ in events:
                if data := key.fileobj.recv(65536):
                    key.data.sendall(data)
                    continue
                ready.unregister(key.fileobj)
                if key.fileobj is other:
                    return  # The site has said everything.
                with contextlib.suppress(OSError):
                    key.data.shutdown(socket.SHUT_WR)
