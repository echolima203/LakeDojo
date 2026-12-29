"""Files attached to a question for Shifu: PDFs, images, and text such as code or a log.

A chat only remembers which files it has. They are put in the request each time it goes to Claude.
"""

import base64
import uuid

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool

from .api import Db, SignedIn, User
from .catalog import FileName

router = APIRouter(prefix="/api/shifu/files")

PER_QUESTION = 5
PER_CHAT = 20
CHAT_BYTES = 30_000_000
PDF_BYTES = 10_000_000
IMAGE_BYTES = 7_000_000  # Claude takes 10 MB, counted after a conversion that adds a third
TEXT_BYTES = 500_000

SIGNS = {
    b"%PDF-": "application/pdf",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF8": "image/gif",
}


def media_type(content: bytes) -> str:
    """Looks at what is in the file, because its name can be wrong."""
    for sign, kind in SIGNS.items():
        if content.startswith(sign):
            return kind
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    try:
        if "\x00" not in content.decode():
            return "text/plain"
    except UnicodeDecodeError:
        pass
    raise HTTPException(
        422, "Shifu can read PDF files, images and text. Save this file as a PDF, or a table as CSV."
    )


def _check_size(kind: str, size: int) -> None:
    limit = {"application/pdf": PDF_BYTES, "text/plain": TEXT_BYTES}.get(kind, IMAGE_BYTES)
    if size > limit:
        shown = f"{limit // 1_000_000} MB" if limit >= 1_000_000 else f"{limit // 1000} KB"
        raise HTTPException(413, f"This file is too large for Shifu. The limit for this kind is {shown}.")


@router.post("", status_code=201)
async def add_file(name: FileName, request: Request, user: SignedIn):
    state = request.app.state

    def store(path) -> dict:
        content = path.read_bytes()
        kind = media_type(content)
        _check_size(kind, len(content))
        is_table = kind == "text/plain" and name.lower().endswith((".csv", ".tsv"))
        with state.pool.connection() as db:
            settings = db.execute(
                "SELECT files, share_values, service, other_images FROM shifu_settings"
            ).fetchone()
            if not settings or not settings["files"]:
                raise HTTPException(403, "An admin has turned off files for Shifu.")
            if settings["service"] == "other":
                if kind == "application/pdf":
                    raise HTTPException(422, "The AI model that Shifu uses here can't read PDF files.")
                if kind != "text/plain" and not settings["other_images"]:
                    raise HTTPException(422, "The AI model that Shifu uses here can't see pictures.")
            if is_table and not settings["share_values"]:
                raise HTTPException(
                    422,
                    "Values from tables are not shared with Shifu here. Make a table of this file instead.",
                )
            db.execute(
                """DELETE FROM chat_files WHERE question_id IS NULL AND added_at < now() - interval '1 day'"""
            )
            file_id = uuid.uuid4()
            db.execute(
                """INSERT INTO chat_files (id, user_id, name, media_type, size, content)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [file_id, user["id"], name, kind, len(content), content],
            )
        return {"id": file_id, "name": name, "media_type": kind}

    path = await state.uploads.receive(request, PDF_BYTES)
    try:
        return await run_in_threadpool(store, path)
    finally:
        path.unlink(missing_ok=True)


@router.get("/{file_id}")
def open_file(file_id: uuid.UUID, user: User, db: Db):
    file = db.execute(
        "SELECT media_type, content FROM chat_files WHERE id = %s AND user_id = %s", [file_id, user["id"]]
    ).fetchone()
    if not file:
        raise HTTPException(404, "This file does not exist any more.")
    # Only pictures are shown. Anything else is a download, so it can't run inside LakeDojo.
    if file["media_type"].startswith("image/"):
        return Response(file["content"], media_type=file["media_type"])
    return Response(
        file["content"],
        media_type="application/octet-stream",
        headers={"Content-Disposition": "attachment"},
    )


@router.delete("/{file_id}", status_code=204)
def drop_file(file_id: uuid.UUID, user: User, db: Db):
    """Only one that was not sent yet. The others go with the chat."""
    db.execute(
        "DELETE FROM chat_files WHERE id = %s AND user_id = %s AND question_id IS NULL", [file_id, user["id"]]
    )


# For the question


def attach(db: psycopg.Connection, user: dict, chat_id: int, question_id: int, ids: list[uuid.UUID]) -> None:
    added = db.execute(
        "UPDATE chat_files SET question_id = %s WHERE id = ANY(%s) AND user_id = %s AND question_id IS NULL",
        [question_id, ids, user["id"]],
    ).rowcount
    if added != len(set(ids)):
        raise HTTPException(422, "One of the files is gone. Attach it again.")
    all_files = db.execute(
        """SELECT count(*) AS number, coalesce(sum(size), 0) AS size
           FROM chat_files JOIN questions q ON q.id = question_id WHERE q.chat_id = %s""",
        [chat_id],
    ).fetchone()
    if all_files["number"] > PER_CHAT or all_files["size"] > CHAT_BYTES:
        limit = f"{PER_CHAT} files or {CHAT_BYTES // 1_000_000} MB"
        raise HTTPException(409, f"A chat can't hold more than {limit}. Start a new one.")


def with_contents(db: psycopg.Connection, user: dict, messages: list[dict]) -> list[dict]:
    """The messages, with the files themselves where the chat only names them."""
    parts = [part for m in messages if isinstance(m["content"], list) for part in m["content"]]
    ids = [part["id"] for part in parts if part["type"] == "file"]
    if not ids:
        return messages
    found = db.execute(
        "SELECT id, name, media_type, content FROM chat_files WHERE id = ANY(%s) AND user_id = %s",
        [[uuid.UUID(i) for i in ids], user["id"]],
    ).fetchall()
    files = {str(file["id"]): _for_claude(file) for file in found}
    return [
        message
        if isinstance(message["content"], str)
        else {
            **message,
            "content": [files[p["id"]] if p["type"] == "file" else p for p in message["content"]],
        }
        for message in messages
    ]


def _for_claude(file: dict) -> dict:
    if file["media_type"] == "text/plain":
        source = {"type": "text", "media_type": "text/plain", "data": bytes(file["content"]).decode()}
    else:
        data = base64.standard_b64encode(file["content"]).decode()
        source = {"type": "base64", "media_type": file["media_type"], "data": data}
    if file["media_type"].startswith("image/"):
        return {"type": "image", "source": source}
    return {"type": "document", "source": source, "title": file["name"]}
