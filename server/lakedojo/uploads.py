"""Files on their way in: received to local disk, then turned into a table or stored."""

import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from fastapi import HTTPException, Request

KEEP_SECONDS = 60 * 60


class Uploads:
    """Holds files between the preview and the moment the table is created."""

    def __init__(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="lakedojo-"))
        self.max_bytes = int(os.environ.get("LAKEDOJO_MAX_UPLOAD_MB", "1024")) * 1024 * 1024
        self._waiting: dict[str, tuple[int, float, str]] = {}

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)

    def new_path(self) -> Path:
        return self.folder / uuid.uuid4().hex

    async def receive(self, request: Request, max_bytes: int | None = None) -> Path:
        """Save the request body. The caller must delete it or pass it to keep()."""
        self._clean()
        path, size = self.new_path(), 0
        max_bytes = min(max_bytes or self.max_bytes, self.max_bytes)
        try:
            with path.open("wb") as out:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > max_bytes:
                        limit = round(max_bytes / 1024 / 1024)
                        raise HTTPException(413, f"This file is too large. The limit is {limit} MB.")
                    out.write(chunk)
            if size == 0:
                raise HTTPException(422, "This file is empty.")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path

    def keep(self, path: Path, user_id: int, kind: str) -> str:
        self._waiting[path.name] = (user_id, time.monotonic(), kind)
        return path.name

    def find(self, upload_id: str, user_id: int) -> tuple[Path, str]:
        """The file and its kind."""
        path, found = self.folder / upload_id, self._waiting.get(upload_id)
        if not found or found[0] != user_id or not path.exists():
            raise HTTPException(404, "This upload has expired. Choose the file again.")
        return path, found[2]

    def drop(self, upload_id: str) -> None:
        self._waiting.pop(upload_id, None)
        (self.folder / upload_id).unlink(missing_ok=True)

    def _clean(self) -> None:
        now = time.monotonic()
        for upload_id, (_, since, _) in list(self._waiting.items()):
            if now - since > KEEP_SECONDS:
                self.drop(upload_id)
