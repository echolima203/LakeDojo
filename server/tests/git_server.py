"""A small Git server for tests, on top of Git's own http-backend. It wants a token."""

import base64
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TOKEN = "test-token"


class GitServer:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.allowed = f"Basic {base64.b64encode(f'x-token-auth:{TOKEN}'.encode()).decode()}"
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.answer(self)

            do_POST = do_GET

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def answer(self, request: BaseHTTPRequestHandler) -> None:
        if request.headers.get("Authorization") != self.allowed:
            request.send_response(401)
            request.send_header("WWW-Authenticate", 'Basic realm="test"')
            request.end_headers()
            return
        path, _, query = request.path.partition("?")
        chunks = []
        if request.headers.get("Transfer-Encoding") == "chunked":
            while size := int(request.rfile.readline(), 16):
                chunks.append(request.rfile.read(size))
                request.rfile.readline()
            request.rfile.readline()
        else:
            chunks.append(request.rfile.read(int(request.headers.get("Content-Length") or 0)))
        body = b"".join(chunks)
        done = subprocess.run(
            ["git", "http-backend"],
            input=body,
            capture_output=True,
            env=os.environ
            | {
                "GIT_PROJECT_ROOT": str(self.folder),
                "GIT_HTTP_EXPORT_ALL": "1",
                "REMOTE_USER": "test",
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "REQUEST_METHOD": request.command,
                "CONTENT_TYPE": request.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
                "HTTP_CONTENT_ENCODING": request.headers.get("Content-Encoding", ""),
                "GIT_PROTOCOL": request.headers.get("Git-Protocol", ""),
            },
        )
        head, _, content = done.stdout.partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line)
        request.send_response(int(headers.pop("Status", "200").split()[0]))
        for name, value in headers.items():
            request.send_header(name, value)
        request.send_header("Content-Length", str(len(content)))
        request.end_headers()
        request.wfile.write(content)

    def make(self, name: str, files: dict[str, str | bytes]) -> "Clone":
        """A new repository on the server, and someone else's copy of it."""
        bare = self.folder / f"{name}.git"
        git("init", "--bare", "-b", "main", str(bare))
        git("-C", str(bare), "config", "uploadpack.allowFilter", "true")
        clone = Clone(self.folder / f"{name}-copy", bare)
        if files:
            clone.push(files)
        return clone

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


class Clone:
    def __init__(self, folder: Path, bare: Path) -> None:
        self.folder = folder
        git("init", "-b", "main", str(folder))
        git("-C", str(folder), "remote", "add", "origin", str(bare))

    def git(self, *command: str) -> str:
        who = ("-c", "user.name=Bob", "-c", "user.email=bob@example.com")
        return git("-C", str(self.folder), *who, *command)

    def push(self, files: dict[str, str | bytes | None]) -> None:
        for name, content in files.items():
            path = self.folder / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        self.git("add", "-A")
        self.git("commit", "-m", "From Bob")
        self.git("push", "origin", "HEAD")

    def pull(self, branch: str = "main") -> dict[str, str]:
        self.git("fetch", "origin", branch)
        self.git("reset", "--hard", "FETCH_HEAD")
        names = self.git("ls-files", "-z").split("\0")
        return {name: (self.folder / name).read_text(errors="replace") for name in names if name}


def git(*command: str) -> str:
    done = subprocess.run(["git", *command], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout
