"""Unpacks ready-built Python packages (wheels) for one notebook. Nothing in them is run.

A process of its own, with a system user that has no other files: python unpack.py FOLDER LIMIT WHEEL...
FOLDER already holds the packages that this notebook had before. LIMIT is in bytes, for all of them.
"""

import csv
import importlib.metadata
import os
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath


class NotUsable(Exception):
    """A problem to show to the user."""


def same_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def place(name: str) -> PurePosixPath | None:
    """Where a file of a wheel belongs, or None when Python doesn't need it."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or "\x00" in name:
        raise NotUsable("This package has a file outside its own folder, so it was not installed.")
    if path.parts and path.parts[0].endswith(".data"):
        # Next to code, a wheel can bring programs, headers and other files. Those are left out.
        if len(path.parts) < 3 or path.parts[1] not in ("purelib", "platlib"):
            return None
        path = PurePosixPath(*path.parts[2:])
    return path if path.parts else None


def remove(folder: Path, name: str) -> None:
    """Take out an earlier version of a package."""
    for info in importlib.metadata.distributions(path=[str(folder)]):
        if same_name(info.metadata["Name"] or "") != same_name(name):
            continue
        for row in csv.reader((info.read_text("RECORD") or "").splitlines()):
            if row and (path := place(row[0])):
                (folder / path).unlink(missing_ok=True)


def unpack(folder: Path, limit: int, wheels: list[Path]) -> None:
    for wheel in wheels:
        remove(folder, wheel.name.split("-")[0])
    left = limit - sum(file.lstat().st_size for file in folder.rglob("*"))
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            for entry in archive.infolist():
                path = place(entry.filename)
                if entry.is_dir() or not path:
                    continue
                target = folder / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.unlink(missing_ok=True)
                with archive.open(entry) as source, target.open("xb") as file:
                    # Counts what really comes out, because the sizes in the file can be wrong.
                    while part := source.read(2**20):
                        left -= len(part)
                        if left < 0:
                            raise NotUsable(
                                f"The packages of one notebook can take {limit // 2**20:,} MB. This is more. "
                                "An admin can raise it with LAKEDOJO_PACKAGES_MB."
                            )
                        file.write(part)
                if entry.external_attr >> 16 & 0o111:
                    target.chmod(0o755)


if __name__ == "__main__":
    os.umask(0o022)
    try:
        unpack(Path(sys.argv[1]), int(sys.argv[2]), [Path(name) for name in sys.argv[3:]])
    except NotUsable as problem:
        sys.exit(str(problem))
    except (zipfile.BadZipFile, NotImplementedError, OSError) as problem:
        sys.exit(f"This package could not be unpacked: {type(problem).__name__}.")
