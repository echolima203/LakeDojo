"""%pip install in a Python cell, for that notebook only.

Notebooks have no network. So the server asks PyPI which packages are needed, downloads them and
hands them to the notebook container, which unpacks them. The server never installs or runs a
package: it only takes ready-built ones (wheels), which bring no code that runs on installing.
"""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Literal

import httpx2
from fastapi import APIRouter
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from psycopg import Connection
from pydantic import BaseModel, StringConstraints

from .api import Admin, Db

router = APIRouter(prefix="/api/packages")

PYPI = "https://pypi.org/simple"
FILES = "https://files.pythonhosted.org/"
CHOOSE_SECONDS = 180
MAX_DOWNLOAD_MB = 1024
MAX_PACKAGES = 200
KEEP_MB = 2048
KEEP_SECONDS = 3600
TIMEOUT = httpx2.Timeout(20, read=60)

AT_TOP = re.compile(r"[ \t]*[%!]pip\b(.*)")
ONLY = "LakeDojo only knows %pip install with the names of packages, such as %pip install plotly"


class PackageError(Exception):
    """A problem to show to the person."""


class Stopped(Exception):
    pass


class PackageSettings(BaseModel):
    allow: Literal["all", "listed", "none"]
    listed: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = []


def read_settings(db: Connection) -> dict:
    return db.execute("SELECT allow, listed FROM package_settings").fetchone()


@router.get("/settings")
def show_settings(_: Admin, db: Db):
    return read_settings(db)


@router.put("/settings")
def change_settings(new: PackageSettings, _: Admin, db: Db):
    listed = sorted({canonicalize_name(name) for name in new.listed})
    return db.execute(
        "UPDATE package_settings SET allow = %s, listed = %s RETURNING allow, listed", [new.allow, listed]
    ).fetchone()


def for_shifu(db: Connection) -> str | None:
    """What Shifu should know, when not every package can be added."""
    settings = read_settings(db)
    if settings["allow"] == "none":
        return "An admin has turned off %pip install, so no packages can be added to notebooks."
    if settings["allow"] == "listed":
        names = ", ".join(settings["listed"]) or "none"
        return f"An admin only allows these packages for %pip install: {names}."
    return None


def split(source: str) -> tuple[list[str], str]:
    """The %pip lines at the top of a cell, and the cell without them. Its lines keep their numbers."""
    lines, found = source.split("\n"), []
    for number, line in enumerate(lines):
        if match := AT_TOP.fullmatch(line.rstrip()):
            found.append(match[1])
            lines[number] = "#"  # Python leaves out empty lines at the top
        elif line.strip() and not line.lstrip().startswith("#"):
            break
    return found, "\n".join(lines) if found else source


def read_line(line: str) -> tuple[list[Requirement], bool]:
    """What one %pip line asks for, and whether it asks for the newest versions."""
    try:
        words = shlex.split(line, comments=True)
    except ValueError:
        raise PackageError(f"{ONLY}.") from None
    if not words or words[0] != "install":
        raise PackageError(f"{ONLY}.")
    wanted, newest = [], False
    for word in words[1:]:
        if word in ("-U", "--upgrade"):
            newest = True
        elif word in ("-q", "-qq", "-qqq", "--quiet"):
            continue
        elif word.startswith("-"):
            raise PackageError(f"{ONLY}. It can't use {word}.")
        else:
            try:
                requirement = Requirement(word)
            except InvalidRequirement:
                requirement = None
            if not requirement or requirement.url or requirement.marker:
                raise PackageError(
                    f"“{word}” is not the name of a package. Packages can only come from PyPI, by name: "
                    "not from a web address, Git or a file."
                )
            wanted.append(requirement)
    if not wanted:
        raise PackageError(f"{ONLY}.")
    return wanted, newest


def check_allowed(settings: dict, wanted: list[Requirement]) -> None:
    if settings["allow"] == "none":
        raise PackageError("An admin has turned off %pip install.")
    if settings["allow"] == "listed":
        names = {canonicalize_name(one.name) for one in wanted}
        if missing := sorted(names - set(settings["listed"])):
            raise PackageError(
                f"An admin has to allow {', '.join(missing)} first, on the page “Packages and web”."
            )


class Package(BaseModel):
    name: str
    version: str
    url: str
    sha256: str

    @property
    def file(self) -> str:
        return self.url.split("#")[0].split("/")[-1].replace("%2B", "+")


def choose(
    wanted: list[Requirement], newest: bool, have: dict[str, str], stopped: Callable[[], bool]
) -> list[Package]:
    """Which packages are needed. Those that the notebook has already stay as they are, if possible."""
    keep = dict(have)
    for one in wanted:
        name = canonicalize_name(one.name)
        if name in keep and (newest or not one.specifier.contains(keep[name], prereleases=True)):
            del keep[name]
    try:
        report = _ask_pip(wanted, keep, stopped)
    except PackageError:
        # Perhaps one of them needs another version of a package that is here. Pip would replace it too.
        report = _ask_pip(wanted, {}, stopped)
    packages = []
    for entry in report["install"]:
        about, source = entry["metadata"], entry["download_info"]
        if have.get(canonicalize_name(about["name"])) == about["version"]:
            continue
        if not source["url"].startswith(FILES) or not source["url"].split("#")[0].endswith(".whl"):
            raise PackageError(f"{about['name']} does not come from PyPI, so it was not installed.")
        packages.append(
            Package(
                name=about["name"],
                version=about["version"],
                url=source["url"],
                sha256=source["archive_info"]["hashes"]["sha256"],
            )
        )
    if len(packages) > MAX_PACKAGES:
        raise PackageError(f"This needs {len(packages)} packages. LakeDojo adds at most {MAX_PACKAGES}.")
    return packages


def _ask_pip(wanted: list[Requirement], keep: dict[str, str], stopped: Callable[[], bool]) -> dict:
    """Pip only chooses here: --dry-run installs nothing, and --only-binary never runs a package's code."""
    with tempfile.TemporaryDirectory(prefix="lakedojo-pip-") as folder:
        fixed, report = Path(folder, "fixed.txt"), Path(folder, "report.json")
        fixed.write_text("".join(f"{name}=={version}\n" for name, version in keep.items()))
        process = subprocess.Popen(
            [
                sys.executable, "-m", "pip", "--isolated", "install", "--dry-run", "--ignore-installed",
                "--only-binary", ":all:", "--index-url", PYPI, "--no-cache-dir", "--no-input", "--quiet",
                "--disable-pip-version-check", "--timeout", "20", "--retries", "1",
                "--report", str(report), "--constraint", str(fixed), "--", *map(str, wanted),
            ],
            cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True,
        )  # fmt: skip
        until = time.monotonic() + CHOOSE_SECONDS
        while True:
            try:
                _, problems = process.communicate(timeout=0.3)
                break
            except subprocess.TimeoutExpired:
                late = time.monotonic() > until
                if late or stopped():
                    process.kill()
                    process.communicate()
                    if late:
                        raise PackageError("Finding the right packages took too long.") from None
                    raise Stopped from None
        if process.returncode:
            raise PackageError(_explain(problems))
        return json.loads(report.read_text())


def _explain(problems: str) -> str:
    if missing := re.search(r"No matching distribution found for (.+)", problems):
        asked = missing[1].split(" (from")[0].strip()
        name = re.match(r"[\w.-]+", asked)[0]
        try:
            page = httpx2.get(f"{PYPI}/{canonicalize_name(name)}/", timeout=TIMEOUT, follow_redirects=True)
        except httpx2.HTTPError:
            return "LakeDojo could not reach PyPI, where packages come from. Check its internet connection."
        if page.status_code == 404:
            return f"PyPI has no package called {name}. Its name can differ from the name you import."
        if page.is_success:
            python = f"Python {sys.version_info.major}.{sys.version_info.minor}"
            return f"PyPI has no ready-built {asked} for {python}. Another version may work."
        return f"PyPI gave an error ({page.status_code}). Try again later."
    if "conflict" in problems.lower():
        lines = [line.strip() for line in problems.splitlines() if " depends on " in line]
        return "\n".join(["These packages need versions that don't go together.", *lines[:10]])
    last = next((line for line in reversed(problems.splitlines()) if line.startswith("ERROR:")), "")
    return f"The packages could not be chosen. {last.removeprefix('ERROR:').strip()}".strip()


class Downloads:
    """Keeps what was downloaded for a while, because each new Python needs its packages again."""

    def __init__(self) -> None:
        where = os.environ.get("LAKEDOJO_PACKAGE_DOWNLOADS")
        self.folder = Path(where) if where else Path(tempfile.gettempdir()) / "lakedojo-packages"

    def get(self, packages: list[Package], stopped: Callable[[], bool]) -> Iterator[tuple[Package, Path]]:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._make_room()
        left = MAX_DOWNLOAD_MB * 2**20
        with httpx2.Client(timeout=TIMEOUT) as client:
            for package in packages:
                path = self.folder / package.sha256
                try:
                    os.utime(path)
                except FileNotFoundError:
                    self._download(client, package, path, left, stopped)
                left -= path.stat().st_size
                yield package, path

    def _download(self, client, package: Package, path: Path, left: int, stopped) -> None:
        check = hashlib.sha256()
        try:
            with tempfile.NamedTemporaryFile(dir=self.folder, prefix="new-") as file:
                with client.stream("GET", package.url) as reply:
                    reply.raise_for_status()
                    for part in reply.iter_bytes(2**20):
                        if stopped():
                            raise Stopped
                        left -= len(part)
                        if left < 0:
                            raise PackageError(
                                f"These packages are larger than {MAX_DOWNLOAD_MB:,} MB together."
                            )
                        check.update(part)
                        file.write(part)
                file.flush()
                if check.hexdigest() != package.sha256:
                    raise PackageError(f"{package.name} did not arrive as PyPI described it. Try again.")
                path.unlink(missing_ok=True)
                os.link(file.name, path)
        except httpx2.HTTPError as problem:
            raise PackageError(f"{package.name} could not be downloaded from PyPI. Try again.") from problem

    def _make_room(self) -> None:
        files = sorted(((f.stat(), f) for f in self.folder.iterdir()), key=lambda found: -found[0].st_mtime)
        total = 0
        for about, file in files:
            total += about.st_size
            if total > KEEP_MB * 2**20 and time.time() - about.st_mtime > KEEP_SECONDS:
                file.unlink(missing_ok=True)


def install(state, user: int, notebook: int, line: str, stopped: Callable[[], bool]) -> Iterator[dict]:
    """Does what one %pip line asks for. Gives events, as a cell does, and "end" last."""
    wanted, newest = read_line(line)
    with state.pool.connection() as db:
        check_allowed(read_settings(db), wanted)
    have = state.python.packages(user, notebook)
    packages = choose(wanted, newest, have, stopped)
    if not packages:
        names = ", ".join(f"{one.name} {have[canonicalize_name(one.name)]}" for one in wanted)
        yield {"type": "text", "text": f"Already here: {names}\n"}
        yield {"type": "end", "status": "done"}
        return
    count = "1 package" if len(packages) == 1 else f"{len(packages)} packages"
    yield {"type": "text", "text": f"Downloading {count} from PyPI\n"}
    files = list(state.downloads.get(packages, stopped))
    if stopped():
        raise Stopped
    for event in state.python.install(user, notebook, files):
        if event["type"] == "end" and event["status"] == "done":
            names = ", ".join(f"{one.name} {one.version}" for one in packages)
            yield {"type": "text", "text": f"Added to this notebook: {names}\n"}
        yield event
