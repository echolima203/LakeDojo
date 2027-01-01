"""Runs the small programs (apps) that people make in LakeDojo, away from everything else.

This runs in a container without any network, as notebooks do. Each app is its own system
user with its own folder, so one app can't read what another one keeps. An app listens on a
Unix socket. The web server passes on what people's browsers ask, and answers the app's SQL
through another socket. It also passes on the calls to web addresses that an admin allows, see
web_door.py.

    /apps/<app>/code      the files of the deployed version. The app can read but not change them.
    /apps/<app>/packages  what its requirements.txt asks for
    /apps/<app>/data      what the app keeps. This is in the backups of LakeDojo.

The protocol is that of server.py: one line of JSON for each request, one for each event.
"""

import asyncio
import collections
import contextlib
import importlib.metadata
import json
import logging
import os
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from server import (
    SEPARATE_USERS,
    SERVER_UID,
    UNPACK_UID,
    Refused,
    clear_shm,
    first_uid,
    memory,
    shm_mb,
    size_mb,
    unpack,
    used_by,
)
from web_door import WebDoor

PLACE = Path(os.environ.get("LAKEDOJO_APPS", "/run/lakedojo-apps"))
HOME = Path(os.environ.get("LAKEDOJO_APPS_HOME", "/apps"))
WORK = Path(os.environ.get("LAKEDOJO_APPS_WORK", "/work"))
MEMORY_MB = int(os.environ.get("LAKEDOJO_APP_MB", "1536"))
# What one app may keep, with the files that it writes while it runs.
DISK_MB = int(os.environ.get("LAKEDOJO_APP_DISK_MB", "500"))
DISK_SECONDS = float(os.environ.get("LAKEDOJO_DISK_CHECK_SECONDS", "3"))
FILE_MB = min(1024, DISK_MB)
MOST = int(os.environ.get("LAKEDOJO_APPS_RUNNING", "8"))
FIRST_UID = first_uid(200_000)
START_SECONDS = 60
MAX_LOG = 100_000
CHUNK = 2**20
HERE = Path(__file__).parent
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")

log = logging.getLogger("lakedojo.apps")
web_door = WebDoor(PLACE / "web" / "web.sock")


class App:
    """One app that runs."""

    def __init__(self, number: int) -> None:
        self.number = number
        self.uid = FIRST_UID + number
        self.home, self.work = HOME / str(number), WORK / str(number)
        self.code, self.packages, self.data = (self.home / name for name in ("code", "packages", "data"))
        self.door = PLACE / "on" / str(number)
        """The folder with its socket. The web server can open it and other apps can't."""
        self.lines: collections.deque[str] = collections.deque()
        self.process: asyncio.subprocess.Process | None = None
        self.started = time.time()
        self.web_key = ""

    def prepare(self) -> None:
        self.home.mkdir(mode=0o711, exist_ok=True)
        self.home.chmod(0o711)
        self._folder(self.data, 0o700, self.uid, self.uid)
        self._folder(self.packages, 0o750, UNPACK_UID, self.uid)

    def _folder(self, path: Path, mode: int, owner: int, group: int) -> None:
        path.mkdir(mode=0o700, exist_ok=True)
        if SEPARATE_USERS:
            os.chown(path, owner, group, follow_symlinks=False)
        path.chmod(mode)

    @property
    def user(self) -> dict:
        return {"user": self.uid, "group": self.uid, "extra_groups": []} if SEPARATE_USERS else {}

    def alive(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def start(self, request: dict) -> None:
        self.prepare()
        for folder in (self.code, self.door, self.work):
            shutil.rmtree(folder, ignore_errors=True)
        self._folder(self.code, 0o750, os.geteuid(), self.uid if SEPARATE_USERS else -1)
        for name, text in request["files"].items():
            if not NAME.fullmatch(name):
                raise Refused(f"“{name}” can't be the name of a file.")
            file = self.code / name
            file.write_text(text)
            if SEPARATE_USERS:
                os.chown(file, -1, self.uid)
            file.chmod(0o640)
        self._folder(self.work, 0o700, self.uid, self.uid)
        # The app may only make its socket here. It can't be a group of the web server.
        self._folder(self.door, 0o730 if SEPARATE_USERS else 0o700, SERVER_UID, self.uid)
        door = self.door / "app.sock"
        self.web_key, web = web_door.environment(app=self.number)
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, "-u", str(HERE / "in_app" / "lakedojo_page.py"),
            str(self.code), str(door), "streamlit" if request["streamlit"] else "page",
            cwd=self.code,
            env={
                "HOME": str(self.work),
                "TMPDIR": str(self.work),
                "PATH": os.environ["PATH"],
                "LANG": "C.UTF-8",
                "PYTHONPATH": f"{self.packages}:{HERE / 'in_app'}",
                "PYTHONDONTWRITEBYTECODE": "1",
                "LAKEDOJO_APP_DATA": str(self.data),
                "LAKEDOJO_TABLES": str(PLACE / "tables" / "tables.sock"),
                "LAKEDOJO_APP_KEY": request["key"],
                # One busy app should not slow everything down.
                "OMP_NUM_THREADS": "2",
                "OPENBLAS_NUM_THREADS": "2",
                **web,
            },
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            preexec_fn=limit,
            **self.user,
        )  # fmt: skip
        if SEPARATE_USERS:
            # If memory runs out, the system should end this and not what looks after it.
            with contextlib.suppress(OSError):
                Path(f"/proc/{self.process.pid}/oom_score_adj").write_text("900")
        self.reading = asyncio.create_task(self._read())
        until = time.monotonic() + START_SECONDS
        while not await self._answers(door):
            if not self.alive() or time.monotonic() > until:
                ended = not self.alive()
                self.stop()
                await asyncio.wait([self.reading], timeout=2)
                why = "The app stopped while it was starting." if ended else "The app did not start in time."
                raise Refused(f"{why}\n{''.join(self.lines)[-4000:].strip()}".strip())
            await asyncio.sleep(0.1)

    async def _answers(self, door: Path) -> bool:
        try:
            # Not a link to the socket of something else.
            if not stat.S_ISSOCK(door.lstat().st_mode):
                return False
            _, writer = await asyncio.open_unix_connection(str(door))
        except OSError:
            return False
        writer.close()
        if SEPARATE_USERS:
            door.chmod(0o666)  # only the web server gets as far as this folder
        return True

    async def _read(self) -> None:
        """Keeps the end of what the app prints."""
        size = 0
        while part := await self.process.stdout.read(8192):
            self.lines.append(part.decode(errors="replace"))
            size += len(self.lines[-1])
            while size > MAX_LOG and len(self.lines) > 1:
                size -= len(self.lines.popleft())

    def stop(self) -> None:
        web_door.forget(self.web_key)
        if self.process:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
        if SEPARATE_USERS:
            # Also ends anything the app left running in the background.
            kill_all = "import os, signal; os.kill(-1, signal.SIGKILL)"
            subprocess.run([sys.executable, "-c", kill_all], **self.user)
            clear_shm(self.uid)
        for folder in (self.door, self.work):
            shutil.rmtree(folder, ignore_errors=True)
        if apps.get(self.number) is self:
            del apps[self.number]
            ended[self.number] = self
            while len(ended) > 100:
                del ended[next(iter(ended))]


apps: dict[int, App] = {}
ended: dict[int, App] = {}
"""For what they printed before they stopped."""
changing: dict[int, asyncio.Lock] = collections.defaultdict(asyncio.Lock)


def too_full(used: float) -> str:
    return (
        f"This app stores {used:,.0f} MB, and {DISK_MB:,} MB is the most, so it was stopped. Nothing that it "
        "stores was removed. Whoever may change the app can open it in LakeDojo and choose “Clear what it "
        "stores” under Log. Then it starts again. An admin can also give all apps more room "
        "(LAKEDOJO_APP_DISK_MB)."
    )


async def end_full() -> None:
    """Stops the apps whose files take more than they may. What they keep stays as it is."""
    alive = {number: (app.uid, app.data, app.work) for number, app in apps.items() if app.alive()}

    def measure() -> dict[int, float]:
        return {number: size_mb(data, work) + shm_mb(uid) for number, (uid, data, work) in alive.items()}

    sizes = await asyncio.to_thread(measure)
    for number, used in sizes.items():
        app = apps.get(number)
        if app and used > DISK_MB:
            app.lines.append(f"\n{too_full(used)}\n")
            app.stop()


async def watch_disk() -> None:
    while True:
        await asyncio.sleep(DISK_SECONDS)
        try:
            await end_full()
        except Exception:
            log.exception("Could not look at the room that apps take")


def limit() -> None:
    """Runs in the new process, before it becomes the app."""
    resource.setrlimit(resource.RLIMIT_DATA, (MEMORY_MB * 2**20,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_MB * 2**20,) * 2)
    if SEPARATE_USERS:
        resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))
    os.umask(0o077)


def built_in() -> dict[str, str]:
    """The packages that every app has, with their versions."""
    return {
        re.sub(r"[-_.]+", "-", package.metadata["Name"]).lower(): package.version
        for package in importlib.metadata.distributions()
        if package.metadata["Name"]
    }


def added(app: App) -> list[str]:
    """What was unpacked for this app the last time."""
    try:
        return json.loads((app.home / "packages.json").read_text())
    except (OSError, ValueError):
        return []


async def install(app: App, request: dict, reader: asyncio.StreamReader) -> None:
    app.stop()
    app.prepare()
    (app.home / "packages.json").unlink(missing_ok=True)
    shutil.rmtree(app.packages, ignore_errors=True)
    app.prepare()
    if why := await unpack(app.packages, HOME / f"new-{app.number}", request["wheels"], reader):
        raise Refused(why)
    (app.home / "packages.json").write_text(json.dumps([wheel["file"] for wheel in request["wheels"]]))


async def start(app: App, request: dict, send) -> None:
    """Starts this version of the app, unless it runs already."""
    if (old := apps.get(app.number)) and old.alive() and not request["again"]:
        return
    if old:
        old.stop()
    if added(app) != request["packages"]:
        await send({"type": "needs_packages"})
        return
    if len(apps) >= MOST:
        await send({"type": "full"})
        return
    if (used := await asyncio.to_thread(size_mb, app.data)) > DISK_MB:
        raise Refused(too_full(used))
    apps[app.number] = app
    try:
        await app.start(request)
    except BaseException:
        app.stop()
        raise


async def save(app: App, writer: asyncio.StreamWriter, send) -> None:
    """Sends what the app keeps, as a tar file in parts."""
    if not app.data.exists():
        return
    # Apps can't write to /tmp themselves, so that what they write is counted. The copy gets a folder there.
    room = Path(tempfile.mkdtemp(prefix=f"save-{app.number}-"))
    try:
        if SEPARATE_USERS:
            os.chown(room, app.uid, app.uid)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(HERE / "keep.py"), "save", str(app.data),
            cwd="/", env={"TMPDIR": str(room)}, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
            **app.user,
        )  # fmt: skip
        while part := await process.stdout.read(CHUNK):
            await send({"type": "part", "size": len(part)})
            writer.write(part)
            await writer.drain()
        problem = await process.stderr.read()
        if await process.wait():
            raise Refused(
                f"What this app keeps could not be saved. {problem.decode(errors='replace')[-300:]}"
            )
    finally:
        shutil.rmtree(room, ignore_errors=True)


async def put_back(app: App, request: dict, reader: asyncio.StreamReader) -> None:
    app.stop()
    shutil.rmtree(app.data, ignore_errors=True)
    app.prepare()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(HERE / "keep.py"), "put_back", str(app.data),
        cwd="/", env={}, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE, start_new_session=True, **app.user,
    )  # fmt: skip
    left = request["size"]
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        while left:
            part = await reader.read(min(left, CHUNK))
            if not part:
                raise ConnectionError
            left -= len(part)
            process.stdin.write(part)
            await process.stdin.drain()
    _, problem = await process.communicate()
    if process.returncode:
        raise Refused(f"What this app kept could not be put back. {problem.decode(errors='replace')[-300:]}")


def remove(app: App) -> None:
    app.stop()
    ended.pop(app.number, None)
    shutil.rmtree(app.home, ignore_errors=True)


def clear(app: App) -> None:
    """Removes what the app stores. Its files and packages stay, and it starts empty the next time."""
    app.stop()
    shutil.rmtree(app.data, ignore_errors=True)
    if app.home.exists():
        app.prepare()


async def answer(request: dict, reader, writer, send) -> None:
    op = request["op"]
    if "app" in request:
        number = int(request["app"])
        async with changing[number]:
            running = apps.get(number)
            app = running or App(number)
            if op == "start":
                await start(App(number), request, send)
            elif op == "install":
                await install(app, request, reader)
            elif op == "stop":
                app.stop()
            elif op == "log":
                shown = running or ended.get(number)
                text = "".join(shown.lines) if shown else ""
                stored = await asyncio.to_thread(size_mb, app.data)
                alive = bool(running and running.alive())
                await send({"type": "log", "text": text, "running": alive, "stored": stored, "most": DISK_MB})
            elif op == "clear":
                await asyncio.to_thread(clear, app)
            elif op == "save":
                await save(app, writer, send)
            elif op == "put_back":
                await put_back(app, request, reader)
            elif op == "remove":
                await asyncio.to_thread(remove, app)
        return
    if op == "list":
        kept = [int(folder.name) for folder in HOME.iterdir() if folder.name.isdigit()]
        running = [number for number, app in apps.items() if app.alive()]
        await send({"type": "apps", "kept": kept, "running": running, "packages": built_in()})
    elif op == "overview":
        found = [
            {"app": number, "seconds": time.time() - app.started, "memory": used_by(app.process)}
            for number, app in list(apps.items())
            if app.alive()
        ]
        await send({"type": "overview", "running": found, "memory": memory(), "most": MOST})
    elif op == "stop_all":
        for app in list(apps.values()):
            app.stop()


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async def send(event: dict) -> None:
        writer.write(json.dumps(event).encode() + b"\n")
        await writer.drain()

    try:
        request = json.loads(await reader.readline())
        try:
            await answer(request, reader, writer, send)
            await send({"type": "end", "status": "done"})
        except Refused as problem:
            await send({"type": "error", "text": str(problem)})
            await send({"type": "end", "status": "failed"})
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    except Exception:
        log.exception("A request failed")
        with contextlib.suppress(ConnectionError):
            await send({"type": "error", "text": "Something went wrong with this app. Try again."})
            await send({"type": "end", "status": "failed"})
    finally:
        writer.close()


async def main() -> None:
    for folder in (PLACE, HOME, WORK, PLACE / "on", PLACE / "tables"):
        folder.mkdir(parents=True, exist_ok=True)
        # Apps may pass through to their own folder, but not look around.
        folder.chmod(0o711 if SEPARATE_USERS else 0o700)
    for left in (*(PLACE / "on").iterdir(), *HOME.glob("new-*")):
        shutil.rmtree(left, ignore_errors=True)
    door = PLACE / "apps.sock"
    door.unlink(missing_ok=True)
    os.umask(0o077)
    # The web server makes its socket in here. Apps can't look inside.
    web_door.socket.parent.mkdir(exist_ok=True)
    if SEPARATE_USERS:
        os.chown(web_door.socket.parent, SERVER_UID, -1)
    await web_door.open()
    server = await asyncio.start_unix_server(handle, str(door), limit=16 * 2**20)
    if SEPARATE_USERS:
        os.chown(door, SERVER_UID, -1)
        os.chown(PLACE / "tables", SERVER_UID, -1)
        # Apps write to a folder of their own, which is counted. Here they may only pass through.
        with contextlib.suppress(OSError):
            os.chmod(tempfile.gettempdir(), 0o711)
    watcher = asyncio.create_task(watch_disk())
    loop, done = asyncio.get_running_loop(), asyncio.Event()
    for sign in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sign, done.set)
    print("Ready to run apps", flush=True)
    await done.wait()
    watcher.cancel()
    for app in list(apps.values()):
        app.stop()
    server.close()


if __name__ == "__main__":
    asyncio.run(main())
