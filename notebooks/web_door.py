"""The way from people's Python, in notebooks and apps, to the web server, for calls to web addresses.

This container has no network. Python's libraries look for a proxy in their environment, and find
this one, at an address that only exists inside the container. It checks which notebook or app asks, and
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
        self.known: dict[str, dict[str, int]] = {}
        """Who has each key: the person and the notebook, or the app."""

    async def open(self) -> None:
        self.server = await asyncio.start_server(self._answer, "127.0.0.1", 0, limit=MAX_HEAD)
        self.port = self.server.sockets[0].getsockname()[1]

    def environment(self, **who: int) -> tuple[str, dict[str, str]]:
        """A new key, and what a Python needs to use it."""
        key = secrets.token_urlsafe(24)
        self.known[key] = who
        address = f"http://lakedojo:{key}@127.0.0.1:{self.port}"
        names = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
        own = "localhost,127.0.0.1"
        return key, {**dict.fromkeys(names, address), "no_proxy": own, "NO_PROXY": own}

    def forget(self, key: str) -> None:
        self.known.pop(key, None)

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        there = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            who = self.known.get(_key(head))
            if not who:
                writer.write(b"HTTP/1.1 407 This key is not known\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                answer, there = await asyncio.open_unix_connection(str(self.socket))
            except OSError:
                writer.write(b"HTTP/1.1 503 LakeDojo can't be reached now\r\nContent-Length: 0\r\n\r\n")
                return
            there.write(json.dumps(who).encode() + b"\n" + head)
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
