"""Runs the Python and Rust of notebooks, away from everything else.

This runs in a container without any network. The web server reaches it through a
Unix socket that only the web server's user can open. Each person's code runs as its
own system user, so people can't read each other's files or memory.

Each connection carries one request: a line of JSON, then `size` bytes when the
request has them. The answer is one line of JSON per event.
"""

import asyncio
import contextlib
import importlib.metadata
import json
import logging
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from jupyter_client.asynchronous import AsyncKernelClient
from jupyter_client.connect import write_connection_file
from web_door import WebDoor

SOCKET = Path(os.environ.get("LAKEDOJO_NOTEBOOK_SOCKET", "/run/lakedojo/notebooks.sock"))
web_door = WebDoor(SOCKET.with_name("web") / "web.sock")
WORK = Path(os.environ.get("LAKEDOJO_NOTEBOOK_WORK", "/work"))
# The packages that people add with %pip install, a folder for each notebook. Emptied at every start.
PACKAGES = Path(os.environ.get("LAKEDOJO_NOTEBOOK_PACKAGES", "/packages"))
PACKAGES_MB = int(os.environ.get("LAKEDOJO_PACKAGES_MB", "1024"))
UNPACK_SECONDS = 180
SERVER_UID = int(os.environ.get("LAKEDOJO_SERVER_UID", "10001"))
MEMORY_MB = int(os.environ.get("LAKEDOJO_NOTEBOOK_USER_MB", "2048"))
IDLE_SECONDS = float(os.environ.get("LAKEDOJO_NOTEBOOK_IDLE_MINUTES", "30")) * 60
# The files that one person's notebooks may keep while they run. Everyone's are in the same place,
# so without a limit one notebook could leave no room for the others.
DISK_MB = int(os.environ.get("LAKEDOJO_NOTEBOOK_DISK_MB", "300"))
DISK_SECONDS = float(os.environ.get("LAKEDOJO_DISK_CHECK_SECONDS", "3"))
# Only root can switch users. Without root (the tests) everything runs as one user.
SEPARATE_USERS = os.geteuid() == 0


def first_uid(usual: int, uid_map: str = "/proc/self/uid_map") -> int:
    """Podman, and Docker without root, give a container only the user numbers up to 65,535."""
    try:
        last = max(int(inside) + int(count) for inside, _, count in map(str.split, open(uid_map)))
    except (OSError, ValueError):
        return usual
    return usual if last > 1_000_000 else 20_000


FIRST_UID = first_uid(100_000)
# Unpacks packages and owns their files, so that people's code can read but not change them.
UNPACK_UID = FIRST_UID - 1
# The Rust compiler and the crates, built with the image. Left out when it was built without Rust.
RUST = Path(os.environ.get("LAKEDOJO_RUST", "/opt/rust"))
# How many may run at once: for each person, and in total. Rust needs about 1 GB for each.
MOST = {"python": (3, 12), "rust": (1, 3)}
MAX_TEXT = 1_000_000
PLOTLY = "application/vnd.plotly.v1+json"
MAX_RICH = 12_000_000
START_SECONDS = 60
STOP_SECONDS = 5

TABLE = "application/vnd.lakedojo.table+json"
WHEEL = re.compile(r"[\w.+!-]+\.whl", re.ASCII)
COLORS = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


log = logging.getLogger("lakedojo.notebooks")


class Refused(Exception):
    """A problem to show to the user."""


class Session:
    """One person's Python or Rust for one notebook."""

    language: str

    def __init__(self, user: int, notebook: int) -> None:
        self.user, self.notebook = user, notebook
        self.busy = False
        self.used = self.started = time.monotonic()
        self.killed = False
        self.full: str | None = None
        """Why it was ended, when its files took too much room."""
        self.home = WORK / "home" / str(user)
        self.folder = WORK / self.language / f"{user}-{notebook}"
        self.results = self.home / f".sql-{notebook}"
        """How the names of the SQL results that Rust can read begin."""

    @property
    def uid(self) -> int:
        return FIRST_UID + self.user

    def alive(self) -> bool:
        return self.process.returncode is None

    async def start(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        for folder in (self.home, self.folder):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._give(folder)
        await self._start()

    async def _start(self) -> None:
        raise NotImplementedError

    def execute(self, code: str, silent: bool = False):
        """Yields what the code prints and shows, then how it ended."""
        raise NotImplementedError

    def interrupt(self) -> None:
        raise NotImplementedError

    async def _launch(self, command: list[str], env: dict, **pipes) -> None:
        options = {"user": self.uid, "group": self.uid, "extra_groups": []} if SEPARATE_USERS else {}
        self.process = await asyncio.create_subprocess_exec(
            *command,
            cwd=self.home,
            env={
                "HOME": str(self.home),
                "TMPDIR": str(self.home),
                "PATH": os.environ["PATH"],
                "LANG": "C.UTF-8",
                **env,
            },
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            preexec_fn=limit,
            **({"stdin": asyncio.subprocess.DEVNULL, "stdout": asyncio.subprocess.DEVNULL} | pipes),
            **options,
        )
        if SEPARATE_USERS:
            # If memory runs out, the system should end this and not the server.
            with contextlib.suppress(OSError):
                Path(f"/proc/{self.process.pid}/oom_score_adj").write_text("900")

    def _give(self, path: Path) -> None:
        if SEPARATE_USERS:
            os.chown(path, self.uid, self.uid, follow_symlinks=False)

    def _signal(self, number: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, number)

    def stop(self) -> None:
        """End this for good. Its variables are lost."""
        self.killed = True
        self._signal(signal.SIGKILL)
        shutil.rmtree(self.folder, ignore_errors=True)
        if running.get((self.user, self.notebook, self.language)) is self:
            del running[self.user, self.notebook, self.language]
        mine = [other for other in running.values() if other.user == self.user]
        if not any(other.notebook == self.notebook for other in mine):
            for file in self.home.glob(f"{self.results.name}-*"):
                file.unlink(missing_ok=True)
        if mine:
            return
        if SEPARATE_USERS:
            # Also ends anything the code left running in the background.
            kill_all = "import os, signal; os.kill(-1, signal.SIGKILL)"
            subprocess.run([sys.executable, "-c", kill_all], user=self.uid, group=self.uid, extra_groups=[])
            clear_shm(self.uid)
        shutil.rmtree(self.home, ignore_errors=True)

    def why_not(self, usual: str) -> str:
        """Why this could not start. When the person's files went over the limit just before, everything
        of theirs was ended, also what was starting, and that is what they need to read."""
        return over.pop(self.user, None) or usual

    def gone(self) -> list[dict]:
        """What to tell when this ended while a cell was running."""
        if self.full:
            over.pop(self.user, None)
            return [{"type": "error", "text": self.full}, {"type": "end", "status": "failed"}]
        if self.killed:
            return [{"type": "end", "status": "stopped", "restarted": True}]
        self.stop()
        name = self.language.capitalize()
        text = f"{name} stopped by itself, most likely because it ran out of memory. "
        text += "Its variables are gone. Run the cells again from the top."
        return [{"type": "error", "text": text}, {"type": "end", "status": "failed"}]


class Python(Session):
    language = "python"

    def __init__(self, user: int, notebook: int) -> None:
        super().__init__(user, notebook)
        self.packages = PACKAGES / f"{user}-{notebook}"

    async def _start(self) -> None:
        self.web_key, web = web_door.environment(user=self.user, notebook=self.notebook)
        shutil.rmtree(self.packages, ignore_errors=True)
        self.packages.mkdir(mode=0o750, parents=True)
        self.packages.chmod(0o750)
        if SEPARATE_USERS:
            os.chown(self.packages, UNPACK_UID, self.uid)
        file, _ = write_connection_file(
            str(self.folder / "c.json"), transport="ipc", ip=str(self.folder / "s"), kernel_name="python3"
        )
        self._give(Path(file))
        await self._launch(
            [
                sys.executable, "-m", "ipykernel_launcher", "-f", file,
                "--InteractiveShellApp.extensions=lakedojo_notebook",
                "--HistoryManager.enabled=False",
            ],
            {
                "PYTHONPATH": str(Path(__file__).parent),
                "LAKEDOJO_PACKAGES": str(self.packages),
                "MPLBACKEND": "module://matplotlib_inline.backend_inline",
                "PLOTLY_RENDERER": "plotly_mimetype",
                # One busy person should not slow everyone down.
                "OMP_NUM_THREADS": "2",
                "OPENBLAS_NUM_THREADS": "2",
                **web,
            },
        )  # fmt: skip
        self.client = AsyncKernelClient(connection_file=file)
        self.client.load_connection_file()
        self.client.start_channels()
        until = time.monotonic() + START_SECONDS
        while True:
            try:
                await self.client.wait_for_ready(timeout=START_SECONDS)
                return
            except (RuntimeError, TimeoutError) as error:
                # The client also calls a slow start a crash, such as the first one after a restart.
                if not self.alive() or time.monotonic() > until:
                    self.stop()
                    raise Refused(self.why_not("Python could not start. Try again.")) from error
                await asyncio.sleep(0.2)

    def interrupt(self) -> None:
        self._signal(signal.SIGINT)

    def stop(self) -> None:
        super().stop()
        web_door.forget(self.web_key)
        shutil.rmtree(self.packages, ignore_errors=True)
        if not self.busy:  # otherwise execute() still reads from them
            self.client.stop_channels()

    async def execute(self, code: str, silent: bool = False):
        request = self.client.execute(code, silent=silent, store_history=not silent, allow_stdin=False)
        status = "done"
        while True:
            try:
                message = await self.client.get_iopub_msg(timeout=0.5)
            except Exception:  # nothing to read yet
                if self.alive() and not self.killed:
                    continue
                for event in self.gone():
                    yield event
                self.client.stop_channels()
                return
            if message["parent_header"].get("msg_id") != request:
                continue
            kind, content = message["msg_type"], message["content"]
            if kind == "status" and content["execution_state"] == "idle":
                yield {"type": "end", "status": status}
                return
            if kind == "clear_output":
                yield {"type": "clear"}
            elif kind == "error":
                if content["ename"] == "KeyboardInterrupt":
                    status = "stopped"
                else:
                    status = "failed"
                    yield {"type": "error", "text": tidy(content)}
            elif kind == "stream":
                yield {"type": "text", "text": COLORS.sub("", content["text"])}
            elif kind in ("display_data", "execute_result"):
                yield rich(content["data"])


class Rust(Session):
    """Rust cells are compiled one by one and run in a process of their own. See rust/runner."""

    language = "rust"

    async def _start(self) -> None:
        if not RUST.exists():
            raise Refused("Rust is not installed here. The guide in docs/ says how to add it.")
        await asyncio.to_thread(self._prepare)
        await self._launch(
            [str(RUST / "bin" / "lakedojo-rust")],
            {
                "PATH": f"{RUST / 'toolchain' / 'bin'}:{os.environ['PATH']}",
                "LD_LIBRARY_PATH": str(RUST / "std"),
                "CARGO_HOME": str(RUST / "cargo"),
                "CARGO_BUILD_JOBS": "2",
                "EVCXR_CONFIG_DIR": str(RUST),
                "EVCXR_TMPDIR": str(self.folder),
                "LAKEDOJO_RESULTS": str(self.results),
                "RAYON_NUM_THREADS": "2",
            },
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=32 * 2**20,
        )
        try:
            async with asyncio.timeout(START_SECONDS):
                event = await self._read()
        except TimeoutError:
            event = None
        if not event:
            self.stop()
            raise Refused(self.why_not("Rust could not start. Try again."))

    def _prepare(self) -> None:
        """A place to compile in, where the crates are links to the ones that were built with the image.

        It is filled where the person's code can't come, and given to them at the end. Filling their own
        folder would let code of theirs put a link in the way, and this copies with the server's rights."""
        built = RUST / "built"
        place = self.folder.with_name(f".{self.folder.name}.new")
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(mode=0o700)
        for name in ("Cargo.toml", "Cargo.lock"):
            shutil.copyfile(built / name, place / name)
        for source, folders, files in os.walk(built / "target"):
            target = place / Path(source).relative_to(built)
            target.mkdir()
            for name in files:
                shutil.copy2(Path(source, name), target / name)
            if target.name == "build":
                for name in folders:
                    (target / name).symlink_to(Path(source, name))
                folders.clear()
        # From the inside out, so that nothing is theirs while its folder can still be walked into.
        for folder, folders, files in os.walk(place, topdown=False):
            for name in (*folders, *files):
                self._give(Path(folder, name))
        shutil.rmtree(self.folder, ignore_errors=True)
        self._give(place)
        place.rename(self.folder)

    async def _read(self) -> dict | None:
        """The next event, or None when Rust has ended."""
        try:
            line = await self.process.stdout.readline()
            return json.loads(line) if line else None
        except ValueError:
            return None

    def _write(self, request: dict) -> None:
        self.process.stdin.write(json.dumps(request).encode() + b"\n")

    def interrupt(self) -> None:
        self._write({"stop": True})

    async def execute(self, code: str, silent: bool = False):
        self._write({"code": code})
        while event := await self._read():
            if "text" in event:
                event["text"] = COLORS.sub("", event["text"])
            yield event
            if event["type"] == "end":
                return
        for event in self.gone():
            yield event


async def within_limits(events):
    """Leaves out what would be too much for the page."""
    text_left, rich_left = MAX_TEXT, MAX_RICH
    async for event in events:
        if event["type"] == "text":
            if text_left <= 0:
                continue
            size = len(event["text"])
            yield {**event, "text": event["text"][:text_left]}
            text_left -= size
            if text_left <= 0:
                yield {"type": "note", "text": "There was more text than can be shown."}
        elif event["type"] in ("table", "image", "plotly", "markdown"):
            if rich_left <= 0:
                continue
            rich_left -= len(json.dumps(event))
            yield event if rich_left > 0 else {"type": "note", "text": "There was more than can be shown."}
        else:
            yield event


LANGUAGES = {language.language: language for language in (Python, Rust)}
running: dict[tuple[int, int, str], Session] = {}
starting = asyncio.Lock()
waiting: dict[tuple[int, int, str], bool] = {}
"""What waits for its Python or Rust to start, and whether the person stopped it meanwhile."""


def size_mb(*folders: Path) -> float:
    """The room that folders take, without following links."""
    blocks, waiting = 0, list(folders)
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    with contextlib.suppress(OSError):
                        blocks += entry.stat(follow_symlinks=False).st_blocks
                        if entry.is_dir(follow_symlinks=False):
                            waiting.append(Path(entry.path))
        except OSError:
            pass  # gone meanwhile
    return blocks * 512 / 2**20


SHM = Path("/dev/shm")
"""Memory that every program may write files to. It is small, and shared by all."""


def shm_entries(uid: int) -> list[os.DirEntry]:
    if not SEPARATE_USERS:
        return []
    try:
        with os.scandir(SHM) as entries:
            return [entry for entry in entries if entry.stat(follow_symlinks=False).st_uid == uid]
    except OSError:
        return []


def shm_mb(uid: int) -> float:
    """What this person or app has in the shared memory."""
    found = 0.0
    for entry in shm_entries(uid):
        with contextlib.suppress(OSError):
            if entry.is_dir(follow_symlinks=False):
                found += size_mb(Path(entry.path))
            found += entry.stat(follow_symlinks=False).st_blocks / 2048
    return found


def clear_shm(uid: int) -> None:
    """Removes what this person or app left in the shared memory. Call it when their programs have ended."""
    for entry in shm_entries(uid):
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.unlink(entry.path)


# These limits count the files that folders show. Someone who means to can still take room that they
# don't show, such as a file that is deleted while a program keeps it open. Counting those by looking
# into running programs was tried and stopped ordinary work by mistake. Closing it for good needs a
# filesystem with a fixed size per person, which the containers have no right to make.
over: dict[int, str] = {}
"""What to tell people whose notebooks were ended for their files, when they run the next cell."""


def too_full(by_user: dict[int, list]) -> dict[int, float]:
    found = {}
    for user, sessions in by_user.items():
        used = size_mb(sessions[0].home, *(session.folder for session in sessions)) + shm_mb(sessions[0].uid)
        if used > DISK_MB:
            found[user] = used
    return found


async def end_full() -> None:
    """Ends the notebooks of people whose files take more than they may. That removes the files."""
    by_user: dict[int, list[Session]] = {}
    for session in list(running.values()):
        by_user.setdefault(session.user, []).append(session)
    for user, used in (await asyncio.to_thread(too_full, by_user)).items():
        sessions = [session for session in running.values() if session.user == user]
        text = (
            f"The files of your notebooks took {used:,.0f} MB, and {DISK_MB:,} MB is the most. Python and "
            "Rust were stopped in all your notebooks, and those files are gone. Tables are not touched. "
            "Write less to files, for example by keeping data in tables, or ask an admin for more room "
            "(LAKEDOJO_NOTEBOOK_DISK_MB). Then run the cells again from the top."
        )
        over[user] = text
        for session in sessions:
            session.full = text
            session.stop()


async def watch_disk() -> None:
    while True:
        await asyncio.sleep(DISK_SECONDS)
        try:
            await end_full()
        except Exception:
            log.exception("Could not look at the room that notebooks take")


def limit() -> None:
    """Runs in the new process, before it becomes Python or Rust."""
    resource.setrlimit(resource.RLIMIT_DATA, (MEMORY_MB * 2**20,) * 2)
    resource.setrlimit(resource.RLIMIT_FSIZE, (DISK_MB * 2**20,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if SEPARATE_USERS:
        resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))
    os.umask(0o077)


# Where the system says what a container uses: the names of today, and those of older systems.
GROUPS = (
    ("memory.current", "memory.max", "memory.stat", "inactive_file"),
    (
        "memory/memory.usage_in_bytes",
        "memory/memory.limit_in_bytes",
        "memory/memory.stat",
        "total_inactive_file",
    ),
)


def memory(place: Path = Path("/sys/fs/cgroup")) -> dict:
    """What this container uses, and may use at most. Empty where the system doesn't tell."""
    for current, most, stat, inactive in GROUPS:
        try:
            # Files that were read stay in memory for as long as nothing else needs the room.
            stats = dict(line.split() for line in (place / stat).read_text().splitlines())
            used = int((place / current).read_text()) - int(stats[inactive])
            limit = (place / most).read_text().strip()
            # Without a limit it says "max", or a number that no computer has.
            return {"used": used, "most": int(limit) if limit != "max" and int(limit) < 2**50 else None}
        except (OSError, KeyError, ValueError):
            continue
    return {}


def used_by(process: asyncio.subprocess.Process) -> int:
    """The memory of a program and of what it started, in bytes."""
    pages = 0
    for folder in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError, IndexError, ValueError):
            # The name of the program comes first and can hold anything, also a bracket.
            after_name = (folder / "stat").read_text().rpartition(")")[2].split()
            if int(after_name[3]) == process.pid:  # the session, which each of ours starts for itself
                pages += int((folder / "statm").read_text().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE")


def overview() -> dict:
    """What runs now, for the status page."""
    now = time.monotonic()
    sessions = [
        {
            "user": session.user,
            "notebook": session.notebook,
            "language": session.language,
            "busy": session.busy,
            "seconds": now - session.started,
            "memory": used_by(session.process),
        }
        for session in list(running.values())
        if session.alive()
    ]
    return {"type": "overview", "running": sessions, "memory": memory()}


def tidy(error: dict) -> str:
    lines = COLORS.sub("", "\n".join(error["traceback"])).splitlines()
    return "\n".join(line for line in lines if not re.fullmatch(r"-{20,}", line)).strip()


def rich(data: dict) -> dict:
    if TABLE in data:
        return {"type": "table", **json.loads(data[TABLE])}
    if "image/png" in data:
        return {"type": "image", "data": data["image/png"].replace("\n", "")}
    if PLOTLY in data:
        figure = data[PLOTLY]
        return {"type": "plotly", "figure": {key: figure.get(key) for key in ("data", "layout")}}
    if "text/markdown" in data:
        return {"type": "markdown", "text": data["text/markdown"][:MAX_TEXT]}
    return {"type": "text", "text": data.get("text/plain", "")[:MAX_TEXT] + "\n"}


async def get_session(user: int, notebook: int, language: str) -> tuple[Session, bool]:
    """This person's Python or Rust for this notebook, and whether it had to be started."""
    async with starting:
        found = running.get((user, notebook, language))
        if found and found.alive():
            found.used = time.monotonic()
            return found, False
        if found:
            found.stop()
        same = [session for session in running.values() if session.language == language]
        idle = sorted((session for session in same if not session.busy), key=lambda session: session.used)
        for_each, in_total = MOST[language]
        if sum(session.user == user for session in same) >= for_each:
            make_room(language, (session for session in idle if session.user == user))
        elif len(same) >= in_total:
            make_room(language, iter(idle))
        session = LANGUAGES[language](user, notebook)
        await session.start()
        running[user, notebook, language] = session
        return session, True


def make_room(language: str, idle) -> None:
    longest = next(iter(idle), None)
    if not longest:
        name = language.capitalize()
        raise Refused(f"Too many notebooks are running {name}. Stop one or wait for it to finish.")
    longest.stop()


async def run(request: dict, reader: asyncio.StreamReader, send) -> None:
    place = request["user"], request["notebook"], request.get("language", "python")
    if why := over.pop(place[0], None):
        raise Refused(why)
    waiting[place] = False
    try:
        session, fresh = await get_session(*place)
    finally:
        stopped = waiting.pop(place, False)
    if session.busy:
        raise Refused(f"{session.language.capitalize()} is still busy with another cell of this notebook.")
    session.busy = True
    try:
        if fresh:
            await send({"type": "started"})
        if stopped:
            await send({"type": "end", "status": "stopped"})
            return
        code, silent = request.get("code", ""), False
        if request["op"] == "put":
            code, silent = await receive(session, request, reader), True
        elif request["op"] == "install":
            code, silent = await install(session, request, reader), False
        async for event in within_limits(session.execute(code, silent)):
            await send(event)
    except ConnectionError:
        # The web server went away, so nobody is waiting for this any more.
        session.interrupt()
    finally:
        session.busy = False
        session.used = time.monotonic()


async def copy(reader: asyncio.StreamReader, file, left: int) -> None:
    while left:
        part = await reader.read(min(left, 2**20))
        if not part:
            raise ConnectionError
        file.write(part)
        left -= len(part)


async def unpack(
    folder: Path, incoming: Path, wheels: list[dict], reader: asyncio.StreamReader
) -> str | None:
    """Unpacks the wheels that follow a request into `folder`. Gives what went wrong."""
    shutil.rmtree(incoming, ignore_errors=True)
    incoming.mkdir(mode=0o700)
    options = {}
    if SEPARATE_USERS:
        os.chown(incoming, UNPACK_UID, UNPACK_UID)
        options = {"user": UNPACK_UID, "group": UNPACK_UID, "extra_groups": []}
    try:
        files = []
        for wheel in wheels:
            if not WHEEL.fullmatch(wheel["file"]):
                raise Refused("This package has a name that can't be used.")
            files.append(incoming / wheel["file"])
            with files[-1].open("xb") as file:
                await copy(reader, file, wheel["size"])
            files[-1].chmod(0o644)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(Path(__file__).with_name("unpack.py")),
            str(folder), str(PACKAGES_MB * 2**20), *map(str, files),
            cwd="/", env={}, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE, start_new_session=True, **options,
        )  # fmt: skip
        try:
            _, problem = await asyncio.wait_for(process.communicate(), UNPACK_SECONDS)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise Refused("Unpacking these packages took too long.") from None
        return problem.decode(errors="replace").strip()[-500:] if process.returncode else None
    finally:
        shutil.rmtree(incoming, ignore_errors=True)


async def install(python: Python, request: dict, reader: asyncio.StreamReader) -> str:
    """Unpacks the wheels that follow the request. The code that it gives makes Python see them."""
    incoming = PACKAGES / f"new-{python.user}-{python.notebook}"
    if why := await unpack(python.packages, incoming, request["wheels"], reader):
        # What is there now may be half of a package.
        python.stop()
        raise Refused(f"{why} Python was restarted, so run the cells again from the top.")
    return f"__import__('lakedojo_notebook').installed({[wheel['name'] for wheel in request['wheels']]!r})"


def versions(user: int, notebook: int) -> dict[str, str]:
    """The packages that a Python cell of this notebook can use, with their versions."""
    folder = PACKAGES / f"{user}-{notebook}"
    found = {}
    for package in (
        *importlib.metadata.distributions(),
        *importlib.metadata.distributions(path=[str(folder)]),
    ):
        if name := package.metadata["Name"]:
            found[re.sub(r"[-_.]+", "-", name).lower()] = package.version
    return found


async def receive(python: Session, request: dict, reader: asyncio.StreamReader) -> str:
    path = python.home / f"result-{time.monotonic_ns()}"
    # Create it as new: the person's own code could have left a link with this name.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    if SEPARATE_USERS:
        os.fchown(descriptor, python.uid, python.uid)
    with os.fdopen(descriptor, "wb") as file:
        await copy(reader, file, request["size"])
    if keep := request.get("keep", False):
        # The home folder can't be swapped for a link, and replace() doesn't follow one.
        path = path.replace(f"{python.results}-{request['name']}.arrow")
    return f"__import__('lakedojo_notebook').load({request['name']!r}, {str(path)!r}, {keep!r})"


async def interrupt(request: dict) -> None:
    place = request["user"], request["notebook"], request.get("language", "python")
    if place in waiting:
        waiting[place] = True
        return
    session = running.get(place)
    if not session:
        return
    session.interrupt()
    until = time.monotonic() + STOP_SECONDS
    while session.busy and time.monotonic() < until:
        await asyncio.sleep(0.1)
    if session.busy:
        session.stop()


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async def send(event: dict) -> None:
        writer.write(json.dumps(event).encode() + b"\n")
        await writer.drain()

    try:
        request = json.loads(await reader.readline())
        try:
            if request["op"] in ("run", "put", "install"):
                await run(request, reader, send)
            elif request["op"] == "interrupt":
                await interrupt(request)
                await send({"type": "end"})
            elif request["op"] == "stop":
                for language in LANGUAGES:
                    if session := running.get((request["user"], request["notebook"], language)):
                        session.stop()
                await send({"type": "end"})
            elif request["op"] == "stop_all":
                for session in list(running.values()):
                    session.stop()
                for folder in ((WORK / "home"), PACKAGES):
                    for left in folder.glob("*"):
                        await asyncio.to_thread(shutil.rmtree, left, ignore_errors=True)
                await send({"type": "end", "status": "done"})
            elif request["op"] == "packages":
                found = await asyncio.to_thread(versions, request["user"], request["notebook"])
                await send({"type": "packages", "packages": found})
                await send({"type": "end"})
            elif request["op"] == "overview":
                await send(overview())
                await send({"type": "end"})
            elif request["op"] == "ping":
                await send({"type": "end"})
        except Refused as problem:
            await send({"type": "error", "text": str(problem)})
            await send({"type": "end", "status": "failed"})
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    except Exception:
        log.exception("A request failed")
        with contextlib.suppress(ConnectionError):
            await send({"type": "error", "text": "Something went wrong while running this. Try again."})
            await send({"type": "end", "status": "failed"})
    finally:
        writer.close()


async def stop_idle() -> None:
    while True:
        await asyncio.sleep(min(60, IDLE_SECONDS))
        for session in list(running.values()):
            if not session.busy and time.monotonic() - session.used > IDLE_SECONDS:
                session.stop()


async def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    PACKAGES.mkdir(parents=True, exist_ok=True)
    for left in PACKAGES.iterdir():
        shutil.rmtree(left, ignore_errors=True)
    SOCKET.unlink(missing_ok=True)
    os.umask(0o077)
    # The web server makes its socket in here. People's code can't look inside.
    web_door.socket.parent.mkdir(exist_ok=True)
    if SEPARATE_USERS:
        os.chown(web_door.socket.parent, SERVER_UID, -1)
    await web_door.open()
    server = await asyncio.start_unix_server(handle, str(SOCKET), limit=16 * 2**20)
    if SEPARATE_USERS:
        os.chown(SOCKET, SERVER_UID, -1)
        # People's code may pass through to its own folder, but not look around.
        for folder in (WORK, PACKAGES, WORK / "home", *(WORK / language for language in LANGUAGES)):
            folder.mkdir(exist_ok=True)
            folder.chmod(0o711)
    cleaner = asyncio.create_task(stop_idle())
    watcher = asyncio.create_task(watch_disk())
    loop, done = asyncio.get_running_loop(), asyncio.Event()
    for sign in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sign, done.set)
    print("Ready to run notebooks", flush=True)
    await done.wait()
    cleaner.cancel()
    watcher.cancel()
    for session in list(running.values()):
        session.stop()
    server.close()


if __name__ == "__main__":
    asyncio.run(main())
