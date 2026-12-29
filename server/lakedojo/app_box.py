"""Talks to the container that runs people's apps. See notebooks/apps.py."""

import json
import os
import socket
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

from .lake import LakeError

MISSING = "The service that runs apps is not there. Ask an admin to check it."


class AppError(LakeError):
    """A problem to show to the person."""


class AppBox:
    def __init__(self) -> None:
        self.place = Path(os.environ.get("LAKEDOJO_APPS", "/run/lakedojo-apps"))

    def door(self, app: int) -> str:
        """The socket where an app listens."""
        return str(self.place / "on" / str(app) / "app.sock")

    def _ask(
        self, request: dict, files: Iterable[Path] = (), body: BinaryIO | None = None
    ) -> Iterator[dict | bytes]:
        with socket.socket(socket.AF_UNIX) as connection:
            try:
                connection.connect(str(self.place / "apps.sock"))
                connection.sendall(json.dumps(request).encode() + b"\n")
                for path in files:
                    with path.open("rb") as file:
                        connection.sendfile(file)
                if body:
                    while part := body.read(2**20):
                        connection.sendall(part)
                with connection.makefile("rb") as answer:
                    for line in answer:
                        event = json.loads(line)
                        if event["type"] == "part":
                            yield answer.read(event["size"])
                        elif event["type"] == "error":
                            raise AppError(event["text"])
                        elif event["type"] == "end":
                            return
                        else:
                            yield event
            except OSError as error:
                raise AppError(MISSING) from error
        raise AppError("The connection to the app was lost. Try again.")

    def about(self) -> dict:
        """Which apps have a folder, which run, and the packages that every app has."""
        return next(self._ask({"op": "list"}))

    def overview(self) -> dict:
        """What runs now, and the memory that it takes."""
        return next(self._ask({"op": "overview"}))

    def start(
        self, app: int, files: dict[str, str], streamlit: bool, packages: list[str], key: str
    ) -> str | None:
        """What has to be done first: "needs_packages", or "full" when too many others run."""
        request = {"op": "start", "app": app, "files": files, "streamlit": streamlit, "again": False}
        answer = list(self._ask({**request, "packages": packages, "key": key}))
        return answer[0]["type"] if answer else None

    def install(self, app: int, wheels: list) -> None:
        about = [
            {"name": package.name, "file": package.file, "size": path.stat().st_size}
            for package, path in wheels
        ]
        request = {"op": "install", "app": app, "wheels": about}
        list(self._ask(request, files=[path for _, path in wheels]))

    def stop(self, app: int) -> None:
        list(self._ask({"op": "stop", "app": app}))

    def stop_all(self) -> None:
        list(self._ask({"op": "stop_all"}))

    def log(self, app: int) -> dict:
        found = next(self._ask({"op": "log", "app": app}))
        return {key: found[key] for key in ("text", "running", "stored", "most")}

    def clear(self, app: int) -> None:
        """Removes what the app stores, and stops it."""
        list(self._ask({"op": "clear", "app": app}))

    def save(self, app: int) -> Iterator[bytes]:
        """What the app keeps, as a tar file."""
        return self._ask({"op": "save", "app": app})

    def put_back(self, app: int, size: int, file: BinaryIO) -> None:
        list(self._ask({"op": "put_back", "app": app, "size": size}, body=file))

    def remove(self, app: int) -> None:
        """Also what it keeps."""
        list(self._ask({"op": "remove", "app": app}))
