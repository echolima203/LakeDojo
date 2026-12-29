"""Copies what an app keeps, for a backup: python keep.py save|put_back FOLDER

Runs as the system user of the app, so it can't reach anything else. A database may be in
use while it is saved, so SQLite makes the copy.
"""

import os
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

BESIDE = ("-wal", "-shm", "-journal")
"""How SQLite calls the files next to a database. A copy made by SQLite doesn't need them."""


def is_database(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(16) == b"SQLite format 3\0"


def save(folder: Path) -> None:
    with (
        tempfile.TemporaryDirectory() as work,
        tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive,
    ):
        copy = Path(work) / "copy"
        for path in sorted(folder.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            name = str(path.relative_to(folder))
            if name.endswith(BESIDE) and Path(str(path).rsplit("-", 1)[0]).exists():
                continue
            if not is_database(path):
                archive.add(path, name)
                continue
            copy.unlink(missing_ok=True)
            source, target = sqlite3.connect(path, timeout=30), sqlite3.connect(copy)
            with source, target:
                source.backup(target)
            source.close()
            target.close()
            archive.add(copy, name)


def put_back(folder: Path) -> None:
    os.umask(0o077)
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        archive.extractall(folder, filter="data")


if __name__ == "__main__":
    {"save": save, "put_back": put_back}[sys.argv[1]](Path(sys.argv[2]))
