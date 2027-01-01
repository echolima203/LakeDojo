"""Answers the SQL of apps.

Apps have no network and no passwords. They ask through a socket, with a key that this server
gave them when they started. An app reads with the rights that its deployer has at that moment.
"""

import contextlib
import hashlib
import hmac
import json
import logging
import socketserver
import threading
import uuid

import pyarrow

from .api import person_in
from .lake import LakeError
from .statement import understand
from .workspace import run_and_record

MAX_ROWS = 1_000_000
MAX_REQUEST = 1_000_000
AT_ONCE = 4
"""How many queries of one app run at the same time. The others wait."""
WAIT_SECONDS = 60
ONLY_READ = "Apps can only read tables. To keep something, use lakedojo.database(), which is the app's own."

log = logging.getLogger("lakedojo")


def key_for(state, app: int, number: int) -> str:
    """Only this server can make it, and it stays the same when this server restarts."""
    name = f"{app}.{number}"
    secret = state.vault.secret.encode()
    return f"{name}.{hmac.new(secret, f'app {name}'.encode(), hashlib.sha256).hexdigest()}"


class AppTables:
    def __init__(self, state) -> None:
        self.state = state
        self.places: dict[int, threading.Semaphore] = {}
        self.lock = threading.Lock()
        self.server: socketserver.ThreadingUnixStreamServer | None = None

    def open(self) -> None:
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            timeout = 30

            def handle(self):
                with contextlib.suppress(OSError):
                    outer.answer(self.rfile, self.wfile)

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            request_queue_size = 64

        folder = self.state.app_box.place / "tables"
        if not folder.is_dir():
            log.warning("Apps can't read tables, because the service that runs apps is not there.")
            return
        door = folder / "tables.sock"
        door.unlink(missing_ok=True)
        self.server = Server(str(door), Handler)
        door.chmod(0o666)  # the key says which app it is
        threading.Thread(target=self.server.serve_forever, daemon=True, name="app-tables").start()

    def close(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def answer(self, asked, out) -> None:
        line = asked.readline(MAX_REQUEST + 1)
        try:
            if len(line) > MAX_REQUEST:
                raise LakeError("This query is too long.")
            request = json.loads(line)
            table = self.read(str(request["key"]), str(request["sql"]), dict(request["values"]))
        except LakeError as problem:
            out.write(json.dumps({"error": str(problem)}).encode() + b"\n")
        except (ValueError, KeyError, TypeError):
            out.write(b'{"error": "LakeDojo does not understand this request."}\n')
        except Exception:
            log.exception("A query of an app failed")
            out.write(b'{"error": "Something went wrong on the server."}\n')
        else:
            out.write(b"{}\n")
            with pyarrow.ipc.new_stream(out, table.schema) as stream:
                stream.write_table(table, max_chunksize=50_000)

    def read(self, key: str, sql: str, values: dict) -> pyarrow.Table:
        app, _, rest = key.partition(".")
        number = rest.partition(".")[0]
        known = app.isdigit() and number.isdigit()
        if not known or not hmac.compare_digest(key_for(self.state, int(app), int(number)), key):
            raise LakeError("This app has to be started again.")
        user = self.reader(int(app), int(number))
        if understand(sql).kind != "select":
            raise LakeError(ONLY_READ)
        with self.lock:
            places = self.places.setdefault(int(app), threading.Semaphore(AT_ONCE))
        if not places.acquire(timeout=WAIT_SECONDS):
            raise LakeError("This app has too many queries running. Try again in a moment.")
        try:
            result = run_and_record(
                self.state,
                user,
                uuid.uuid4(),
                sql,
                int(app),
                keep=MAX_ROWS,
                for_job=True,  # so that the person who deployed it can go on working
                values={str(name): None if value is None else str(value) for name, value in values.items()},
                minutes=self.state.runner.minutes,
                source="app",
            )
        finally:
            places.release()
        if result["status"] != "done":
            raise LakeError(result["error"] or "The query was stopped.")
        return result["data"]

    def reader(self, app: int, number: int) -> dict:
        """The person with whose rights this app reads."""
        with self.state.pool.connection() as db:
            found = db.execute(
                """SELECT d.user_id, i.workspace_id FROM deployments d JOIN items i ON i.id = d.item_id
                   WHERE d.item_id = %s AND d.number = %s""",
                [app, number],
            ).fetchone()
            user = found and person_in(db, found["user_id"], found["workspace_id"])
        if not user:
            raise LakeError(
                "This app can't read tables, because it was deployed again, or the person who deployed it "
                "has left this workspace or their account is switched off."
            )
        return user
