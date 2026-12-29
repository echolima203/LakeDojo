"""Talks to the notebook container, which runs people's Python and Rust. See notebooks/server.py."""

import json
import os
import socket
from collections.abc import Iterable, Iterator
from pathlib import Path

MISSING = "The notebooks service is not running. Ask an admin to check it."


class PythonUnavailable(Exception):
    pass


class PythonCells:
    def __init__(self) -> None:
        self.path = os.environ.get("LAKEDOJO_NOTEBOOK_SOCKET", "/run/lakedojo/notebooks.sock")

    def _ask(self, request: dict, data: bytes = b"", files: Iterable[Path] = ()) -> Iterator[dict]:
        with socket.socket(socket.AF_UNIX) as connection:
            try:
                connection.connect(self.path)
                connection.sendall(json.dumps(request).encode() + b"\n")
                if data:  # sending nothing fails when the answer is complete already
                    connection.sendall(data)
                for path in files:
                    with path.open("rb") as file:
                        connection.sendfile(file)
                with connection.makefile("rb") as answer:
                    for line in answer:
                        event = json.loads(line)
                        yield event
                        if event["type"] == "end":
                            return
            except OSError as error:
                raise PythonUnavailable(MISSING) from error
        raise PythonUnavailable("The connection to this notebook was lost. Run the cell again.")

    def run(self, user: int, notebook: int, code: str, language: str = "python") -> Iterator[dict]:
        request = {"op": "run", "user": user, "notebook": notebook, "language": language}
        return self._ask({**request, "code": code})

    def put(self, user: int, notebook: int, name: str, table, keep: bool = False) -> Iterator[dict]:
        """Give Python an Arrow table as a DataFrame called `name`. Rust can read it too with `keep`."""
        import pyarrow

        sink = pyarrow.BufferOutputStream()
        with pyarrow.ipc.new_stream(sink, table.schema) as stream:
            stream.write_table(table)
        data = sink.getvalue()
        request = {"op": "put", "user": user, "notebook": notebook, "name": name}
        return self._ask({**request, "size": data.size, "keep": keep}, data)

    def packages(self, user: int, notebook: int) -> dict[str, str]:
        """The packages that Python has in this notebook, with their versions."""
        answer = self._ask({"op": "packages", "user": user, "notebook": notebook})
        return next(event["packages"] for event in answer if event["type"] == "packages")

    def install(self, user: int, notebook: int, wheels: list) -> Iterator[dict]:
        """Add packages to the Python of this notebook. Each is a package with its downloaded file."""
        about = [
            {"name": package.name, "file": package.file, "size": path.stat().st_size}
            for package, path in wheels
        ]
        request = {"op": "install", "user": user, "notebook": notebook, "wheels": about}
        return self._ask(request, files=[path for _, path in wheels])

    def overview(self) -> dict:
        """What runs now, and the memory that it takes."""
        return next(event for event in self._ask({"op": "overview"}) if event["type"] == "overview")

    def interrupt(self, user: int, notebook: int, language: str = "python") -> None:
        list(self._ask({"op": "interrupt", "user": user, "notebook": notebook, "language": language}))

    def stop_all(self) -> None:
        """End everyone's Python and Rust, and forget their files."""
        list(self._ask({"op": "stop_all"}))

    def stop(self, user: int, notebook: int) -> None:
        """End the Python and the Rust of this notebook."""
        list(self._ask({"op": "stop", "user": user, "notebook": notebook}))
