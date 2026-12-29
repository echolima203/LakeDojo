"""Lets Python in notebooks call web addresses, as far as an admin allows it.

Notebooks have no network. What they ask of the web comes through a socket to this server, which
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

router = APIRouter(prefix="/api/web-access")

MAX_HEAD = 64 * 1024
CONNECT_SECONDS = 15
IDLE_SECONDS = 300
AT_ONCE = 32
"""How many calls of one person go on at the same time."""
MAX_BLOCKED = 5
AI_CALL = "POST http://ai.lakedojo/ask "
"""ai_query in notebooks/lakedojo_notebook.py comes the same way, but it goes no further than here."""
NAME = re.compile(r"(\*\.)?([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z][a-z0-9-]{1,62}")
"""No ending of a site begins with a digit, so this leaves out bare IP addresses."""
# Public by its number, but inside Azure it answers questions about the machine.
CLOSED = {ipaddress.ip_address("168.63.129.16")}
NAT64 = ipaddress.ip_network("64:ff9b::/96")
OFF = "An admin has turned off web addresses for notebooks."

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


def read_settings(db: Connection) -> dict:
    return db.execute("SELECT allow, listed FROM web_access").fetchone()


@router.get("/settings")
def show_settings(_: Admin, db: Db):
    return read_settings(db)


@router.put("/settings")
def change_settings(new: WebSettings, _: Admin, db: Db):
    return db.execute(
        "UPDATE web_access SET allow = %s, listed = %s RETURNING allow, listed",
        [new.allow, sorted({site_name(one) for one in new.listed})],
    ).fetchone()


@router.post("/sites")
def allow_site(new: NewSite, _: Admin, db: Db):
    """Adds one site to the list, from the message under a cell."""
    settings = db.execute(
        """UPDATE web_access SET listed = ARRAY(SELECT DISTINCT unnest(listed || %s::text) ORDER BY 1)
           WHERE allow <> 'none' RETURNING allow, listed""",
        [site_name(new.site)],
    ).fetchone()
    if not settings:
        raise HTTPException(409, f"{OFF} Change that on the page “Packages and web”.")
    return settings


def for_shifu(db: Connection) -> str:
    settings = read_settings(db)
    if settings["allow"] == "none":
        return f"{OFF} So Python in a notebook can't call any web address."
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
        raise Refused(f"Notebooks can't use port {port}.")
    try:
        found = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Refused(f"There is no site called {name}.") from None
    if not all(is_public(where[0]) for *_, where in found):
        raise Refused(f"{name} is not on the public internet. Notebooks can't reach private networks.")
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
    def __init__(self, state) -> None:
        self.state = state
        self.folder = Path(state.python.path).with_name("web")
        self.blocked: dict[tuple[int, int], dict[str, None]] = {}
        """The sites that a notebook asked for in vain, for each person and notebook."""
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
            log.warning("Notebooks can't call web addresses, because the notebooks service is not there.")
            return
        os.chmod(door, 0o600)
        threading.Thread(target=self.server.serve_forever, daemon=True, name="web-door").start()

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

    def answer(self, asked: socket.socket) -> None:
        """One call. The notebooks service says in the first line who asks. The rest is for a proxy."""
        asked.settimeout(30)
        who, _, data = _read_until(asked, b"\n").partition(b"\n")
        person = json.loads(who)
        user, notebook = int(person["user"]), int(person["notebook"])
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
            if text.startswith(AI_CALL):
                self.state.ai.from_python(asked, user, notebook, text.split("\r\n")[1:], rest)
            else:
                self._pass_on(asked, user, notebook, text, rest)
        finally:
            with self.lock:
                self.busy[user] -= 1
                if not self.busy[user]:
                    del self.busy[user]

    def _pass_on(self, asked: socket.socket, user: int, notebook: int, head: str, rest: bytes) -> None:
        first, *headers = head.split("\r\n")
        try:
            method, name, port, path = read_target(first)
        except ValueError:
            return _refuse(asked, 400, "LakeDojo does not understand this web address.")
        try:
            self._check(user, notebook, name)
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

    def _check(self, user: int, notebook: int, name: str) -> None:
        with self.state.pool.connection() as db:
            settings = read_settings(db)
        if settings["allow"] == "none":
            raise Refused(OFF)
        if settings["allow"] == "all" or is_listed(name, settings["listed"]):
            return
        try:
            site = site_name(name)
        except HTTPException:
            raise Refused(
                f"LakeDojo blocked {name}. Only sites with a name, such as api.example.com, can be allowed."
            ) from None
        with self.lock:
            sites = self.blocked.setdefault((user, notebook), {})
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
