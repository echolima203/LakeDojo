"""The way from people's Python to the web server, for calls to web addresses.

This container has no network. Python's libraries look for a proxy in their environment, and find
this one, at an address that only exists inside the container. It checks which notebook asks, and
passes everything on through a socket. The web server then decides what is allowed.
"""

import asyncio
import base64
import binascii
import contextlib
import json
import secrets
from pathlib import Path

MAX_HEAD = 64 * 1024


class WebDoor:
    def __init__(self, socket: Path) -> None:
        self.socket = socket
        self.port = 0
        self.known: dict[str, tuple[int, int]] = {}
        """The person and the notebook of each key."""

    async def open(self) -> None:
        self.server = await asyncio.start_server(self._answer, "127.0.0.1", 0, limit=MAX_HEAD)
        self.port = self.server.sockets[0].getsockname()[1]

    def environment(self, user: int, notebook: int) -> tuple[str, dict[str, str]]:
        """A new key, and what a Python needs to use it."""
        key = secrets.token_urlsafe(24)
        self.known[key] = (user, notebook)
        address = f"http://notebook:{key}@127.0.0.1:{self.port}"
        names = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
        own = "localhost,127.0.0.1"
        return key, {**dict.fromkeys(names, address), "no_proxy": own, "NO_PROXY": own}

    def forget(self, key: str) -> None:
        self.known.pop(key, None)

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        there = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            place = self.known.get(_key(head))
            if not place:
                writer.write(b"HTTP/1.1 407 This is not your notebook\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                answer, there = await asyncio.open_unix_connection(str(self.socket))
            except OSError:
                writer.write(b"HTTP/1.1 503 LakeDojo can't be reached now\r\nContent-Length: 0\r\n\r\n")
                return
            who = json.dumps({"user": place[0], "notebook": place[1]}).encode()
            there.write(who + b"\n" + head)
            asking = asyncio.create_task(_copy(reader, there))
            await _copy(answer, writer)
            asking.cancel()
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            for side in (writer, there):
                if side:
                    side.close()


def _key(head: bytes) -> str:
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"proxy-authorization":
            with contextlib.suppress(ValueError, IndexError, binascii.Error):
                return base64.b64decode(value.split()[1]).decode().partition(":")[2]
    return ""


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while part := await reader.read(65536):
            writer.write(part)
            await writer.drain()
        writer.write_eof()
