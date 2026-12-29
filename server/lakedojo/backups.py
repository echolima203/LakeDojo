"""Backups: made by an admin or every night, kept in a folder, and put back.

A backup holds everything of everyone, so only admins come here.
"""

import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints

from . import backup_file
from .api import Admin, Db
from .backup_file import BackupError
from .lake import LakeError
from .schedule import Zone

router = APIRouter(prefix="/api/backups")

NAME = re.compile(r"lakedojo-(\d{8}-\d{6})-(manual|daily|before-restore|uploaded)\.zip")
HOUR = 3
KEEP_BEFORE_RESTORE = 3
CLOSED = "An admin is putting back a backup. LakeDojo opens again when that is done."

log = logging.getLogger("lakedojo")


class Backups:
    """`close` and `open_again` stop and start everything else that works in the background."""

    def __init__(self, state, close: Callable[[], None], open_again: Callable[[], None]) -> None:
        self.state, self._close, self._open_again = state, close, open_again
        self.folder = Path(os.environ.get("LAKEDOJO_BACKUP_FOLDER", "/backups"))
        self.seconds = float(os.environ.get("LAKEDOJO_JOBS_CHECK_SECONDS", "10")) * 6
        self.work: dict | None = None
        """What is going on, or how the last work ended."""
        self.closed_for_restore = False
        self._abouts: dict[tuple[str, int], dict] = {}
        self._lock = threading.Lock()
        self._ended = threading.Event()

    def open(self) -> None:
        if self.usable():
            for left in self.folder.glob(".work-*"):
                shutil.rmtree(left, ignore_errors=True)
            for left in self.folder.glob(".part-*"):
                left.unlink(missing_ok=True)
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self) -> None:
        self._ended.set()

    def usable(self) -> bool:
        return self.folder.is_dir() and os.access(self.folder, os.W_OK)

    def path(self, name: str) -> Path:
        if not NAME.fullmatch(name) or not (path := self.folder / name).is_file():
            raise HTTPException(404, "This backup does not exist any more.")
        return path

    def new_path(self, kind: str) -> Path:
        while True:
            path = self.folder / f"lakedojo-{datetime.now(UTC):%Y%m%d-%H%M%S}-{kind}.zip"
            if not path.exists():
                return path
            time.sleep(0.2)

    def all(self) -> list[dict]:
        found = []
        for path in self.folder.glob("lakedojo-*.zip"):
            if not (parts := NAME.fullmatch(path.name)):
                continue
            size = path.stat().st_size
            entry = {"name": path.name, "kind": parts[2], "size": size, "problem": None, "secrets": "here"}
            key = path.name, size
            try:
                about = self._abouts.get(key) or backup_file.read_about(path)
                self._abouts[key] = about
                entry |= {
                    "made_at": about["made_at"],
                    "tables": len(about["tables"]),
                    "files": len(about["files"]),
                    "people": about["people"],
                }
                if not backup_file.same_key(about, self.state.vault):
                    entry["secrets"] = "password" if about["key"] else "lost"
            except BackupError as problem:
                made = datetime.strptime(parts[1], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
                entry |= {"made_at": made.isoformat(), "problem": str(problem)}
            found.append(entry)
        return sorted(found, key=lambda entry: entry["made_at"], reverse=True)

    # The work itself, one thing at a time

    def _begin(self, kind: str) -> None:
        if not self.usable():
            raise HTTPException(422, f"LakeDojo can't write in the folder for backups, {self.folder}.")
        with self._lock:
            if self.work and not self.work["ended"]:
                raise HTTPException(409, "Another backup is still being made or put back.")
            self.work = {"kind": kind, "text": "", "done": 0, "total": 0, "ended": False, "error": None}

    def _tell(self, text: str, done: int, total: int) -> None:
        self.work |= {"text": text, "done": done, "total": total}

    def _end(self, error: str | None) -> None:
        self.work |= {"ended": True, "error": error}

    def start(self, kind: str = "manual") -> None:
        self._begin("backup")
        threading.Thread(target=self._back_up, args=[kind], daemon=True).start()

    def _back_up(self, kind: str) -> None:
        error = None
        try:
            self.make(kind)
        except Exception as problem:
            error = _reason(problem)
        self._end(error)
        if kind == "daily" and error:
            self._warn_admins(error)

    def make(self, kind: str) -> Path:
        with self.state.pool.connection() as db:
            settings = db.execute("SELECT * FROM backup_settings").fetchone()
        password = None
        if settings["password"] and kind != "before-restore":
            password = self.state.vault.unlock(settings["password"])
        path = self.new_path(kind)
        part = self.folder / f".part-{path.name}"
        try:
            backup_file.write(
                part, self.state.lake, self.state.vault, self.state.app_box, password, self._tell
            )
            part.rename(path)
        finally:
            part.unlink(missing_ok=True)
        keep = {"daily": settings["keep"], "before-restore": KEEP_BEFORE_RESTORE}.get(kind)
        if keep:
            for old in sorted(self.folder.glob(f"lakedojo-*-{kind}.zip"))[:-keep]:
                if NAME.fullmatch(old.name):
                    old.unlink(missing_ok=True)
        return path

    def restore(self, path: Path, password: str | None) -> None:
        about = backup_file.read_about(path)
        theirs = None
        if password and about["key"] and not backup_file.same_key(about, self.state.vault):
            theirs = backup_file.its_vault(about, password)
        self._begin("restore")
        threading.Thread(target=self._restore, args=[path, theirs], daemon=True).start()

    def _restore(self, path: Path, theirs) -> None:
        error = None
        try:
            backup_file.check(path, self._tell)
            safety = self.make("before-restore")
            self.closed_for_restore = True
            self._tell("Stopping what is running", 0, 0)
            self._close()
            lake, vault = self.state.lake, self.state.vault
            try:
                backup_file.put_back(path, lake, vault, theirs, self.state.app_box, self._tell)
            except Exception as problem:
                error = f"{_reason(problem)} Everything is as it was before."
                try:
                    backup_file.put_back_tables(safety, lake, self.state.app_box, self._tell)
                except Exception as second:
                    error = (
                        f"{_reason(problem)} Some tables may have changed, and putting them back failed too: "
                        f"{_reason(second)} All of it is in the backup {safety.name}."
                    )
        except Exception as problem:
            error = _reason(problem)
        finally:
            if self.closed_for_restore:
                try:
                    self._open_again()
                except Exception as problem:
                    log.exception("LakeDojo could not start again after a restore")
                    error = f"{error or ''} LakeDojo must be restarted: {_reason(problem)}".strip()
                self.closed_for_restore = False
            self._end(error)

    # Every night

    def _watch(self) -> None:
        while not self._ended.wait(self.seconds):
            try:
                if not self.closed_for_restore and self._is_due(datetime.now(UTC)):
                    self.start("daily")
            except HTTPException:
                pass  # Something else is being done, or the folder can't be used. The page says so.
            except Exception:
                log.exception("Could not look whether a backup is due")

    def _is_due(self, now: datetime) -> bool:
        with self.state.pool.connection() as db:
            settings = db.execute("SELECT daily, zone FROM backup_settings").fetchone()
        if not settings["daily"] or (self.work and not self.work["ended"]):
            return False
        here = now.astimezone(ZoneInfo(settings["zone"]))
        due = here.replace(hour=HOUR, minute=0, second=0, microsecond=0)
        # After a night when the computer was off, it is made as soon as LakeDojo runs again.
        due = (due if due <= here else due - timedelta(days=1)).astimezone(UTC)
        newest = max((p.name for p in self.folder.glob("lakedojo-*-daily.zip")), default="")
        if newest >= f"lakedojo-{due:%Y%m%d-%H%M%S}":
            return False
        # Not again and again when it fails.
        failed = self.work and self.work["error"] and self.work.get("daily_at")
        return not (failed and failed >= due)

    def _warn_admins(self, error: str) -> None:
        self.work["daily_at"] = datetime.now(UTC)
        with self.state.pool.connection() as db:
            admins = db.execute("SELECT id FROM users WHERE role = 'admin' AND active").fetchall()
        for admin in admins:
            notify = {"mail": True, "channels": [], "good": False}
            self.state.notices.tell(admin["id"], notify, "The daily backup failed", "", "/backups", error)


def _reason(problem: Exception) -> str:
    if isinstance(problem, LakeError):
        return str(problem)
    log.error("A backup or restore failed", exc_info=problem)
    if isinstance(problem, OSError) and problem.errno == 28:
        return "There is no space left on the disk."
    return "Something went wrong on the server. The log has the details."


# The page


class BackupSettings(BaseModel):
    daily: bool
    keep: Annotated[int, Field(ge=1, le=365)]
    zone: Zone
    password: Annotated[str, StringConstraints(max_length=200)] | None = None
    """Left out to keep the current one, and empty to have none."""


class Restore(BaseModel):
    password: Annotated[str, StringConstraints(max_length=200)] | None = None


def _backups(request: Request) -> Backups:
    return request.app.state.backups


@router.get("")
def list_backups(_: Admin, db: Db, request: Request):
    backups = _backups(request)
    settings = db.execute("SELECT daily, keep, zone, password FROM backup_settings").fetchone()
    settings["password"] = settings["password"] is not None
    usable = backups.usable()
    work = backups.work and {key: value for key, value in backups.work.items() if key != "daily_at"}
    return {
        "backups": backups.all() if usable else [],
        "settings": settings,
        "work": work,
        "free": shutil.disk_usage(backups.folder).free if usable else None,
        "folder": str(backups.folder),
        "usable": usable,
    }


@router.get("/progress")
def progress(request: Request):
    """For everyone, because nobody is signed in during a restore. So it says nothing about the content."""
    return {"restoring": _backups(request).closed_for_restore}


@router.post("", status_code=202)
def make_backup(_: Admin, request: Request):
    _backups(request).start()


@router.put("/settings", status_code=204)
def change_settings(new: BackupSettings, _: Admin, db: Db, request: Request):
    if new.password and len(new.password) < 8:
        raise HTTPException(422, "The password needs at least 8 characters.")
    db.execute("UPDATE backup_settings SET daily = %s, keep = %s, zone = %s", [new.daily, new.keep, new.zone])
    if new.password is not None:
        locked = request.app.state.vault.lock(new.password) if new.password else None
        db.execute("UPDATE backup_settings SET password = %s", [locked])


@router.post("/upload", status_code=201)
async def upload(_: Admin, request: Request):
    backups = _backups(request)
    if not backups.usable():
        raise HTTPException(422, f"LakeDojo can't write in the folder for backups, {backups.folder}.")
    path = backups.new_path("uploaded")
    part = backups.folder / f".part-{path.name}"
    try:
        with part.open("wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
        backup_file.read_about(part)
        part.rename(path)
    except BackupError as problem:
        raise HTTPException(422, str(problem)) from None
    except OSError as problem:
        raise HTTPException(507, _reason(problem)) from None
    finally:
        part.unlink(missing_ok=True)
    return {"name": path.name}


@router.get("/files/{name}")
def download(name: str, _: Admin, request: Request):
    return FileResponse(_backups(request).path(name), media_type="application/zip", filename=name)


@router.delete("/files/{name}", status_code=204)
def delete(name: str, _: Admin, request: Request):
    backups = _backups(request)
    if backups.work and not backups.work["ended"]:
        raise HTTPException(409, "Wait until the current work is done.")
    backups.path(name).unlink(missing_ok=True)


@router.post("/files/{name}/restore", status_code=202)
def restore(name: str, new: Restore, _: Admin, request: Request):
    backups = _backups(request)
    try:
        backups.restore(backups.path(name), new.password)
    except BackupError as problem:
        raise HTTPException(422, str(problem)) from None
