"""What Shifu remembers in every chat: facts and wishes of one person, or of everyone here.

Shifu can only propose one. It is saved when the person clicks, with the text that they saw, so
nothing in a table, a file or a page can save something by itself.
"""

import re
import unicodedata
import uuid
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import AfterValidator, BaseModel, StringConstraints

from .api import Db, User, mine

router = APIRouter(prefix="/api/shifu")

MAX_MEMORIES = 50
"""For everyone together, and for each person. Shifu gets all of them with each question."""
MAX_LENGTH = 300
MAX_PROPOSED = 3
"""In one answer."""
MAX_NAMED = 5
"""Values in a warning."""

VISIBLE = """FROM shifu_memories m LEFT JOIN users u ON u.id = m.updated_by
             WHERE user_id = %s OR user_id IS NULL ORDER BY user_id NULLS FIRST, m.id"""


def one_line(text: str) -> str:
    """Without line ends and signs that can't be seen, so that people see all of what they save."""
    joiners = "\u200c\u200d"  # Some languages write with these.
    seen = (c if c in joiners or unicodedata.category(c)[0] != "C" else " " for c in text)
    return " ".join("".join(seen).split())


def _checked(text: str) -> str:
    text = one_line(text)
    if not text.strip("\u200c\u200d "):
        raise ValueError("Write what Shifu should remember.")
    return text


class Memory(BaseModel):
    text: Annotated[str, StringConstraints(max_length=MAX_LENGTH), AfterValidator(_checked)]
    for_everyone: bool = False


class Accepted(Memory):
    shown_values: bool = False
    """The admin saw which values from tables are in it, and wants it for everyone."""


# Keeping them


def _owner(user: dict, for_everyone: bool) -> int | None:
    if for_everyone and user["role"] != "admin":
        raise HTTPException(403, "Only an admin can do this for everyone.")
    return None if for_everyone else user["id"]


def list_memories(db: psycopg.Connection, user: dict) -> list[dict]:
    return db.execute(
        f"""SELECT m.id, text, user_id IS NULL AS for_everyone, u.name AS updated_by, updated_at
            {VISIBLE}""",
        [user["id"]],
    ).fetchall()


def _find(db: psycopg.Connection, user: dict, memory_id: int) -> dict | None:
    return next((memory for memory in list_memories(db, user) if memory["id"] == memory_id), None)


def _find_to_change(db: psycopg.Connection, user: dict, memory_id: int) -> None:
    found = _find(db, user, memory_id)
    if not found:
        raise HTTPException(404, "Shifu does not remember this any more.")
    _owner(user, found["for_everyone"])


def _save(db: psycopg.Connection, user: dict, new: Memory, memory_id: int | None = None) -> dict:
    owner = _owner(user, new.for_everyone)
    if memory_id is not None:
        _find_to_change(db, user, memory_id)
    # One at a time, so that the limit holds.
    db.execute("SELECT pg_advisory_xact_lock(hashtext('shifu_memories'), %s)", [owner or 0])
    others = db.execute(
        """SELECT count(*) AS n FROM shifu_memories
           WHERE user_id IS NOT DISTINCT FROM %s AND id IS DISTINCT FROM %s""",
        [owner, memory_id],
    ).fetchone()["n"]
    if others >= MAX_MEMORIES:
        whose = "for everyone" if new.for_everyone else "for you"
        raise HTTPException(
            409, f"Shifu can't remember more than {MAX_MEMORIES} things {whose}. Delete one first."
        )
    try:
        if memory_id is None:
            return db.execute(
                "INSERT INTO shifu_memories (user_id, text, updated_by) VALUES (%s, %s, %s) RETURNING id",
                [owner, new.text, user["id"]],
            ).fetchone()
        return db.execute(
            """UPDATE shifu_memories SET user_id = %s, text = %s, updated_by = %s, updated_at = now()
               WHERE id = %s RETURNING id""",
            [owner, new.text, user["id"], memory_id],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "Shifu already remembers this.") from None


@router.get("/memories")
def show_memories(user: User, db: Db):
    return list_memories(db, user)


@router.post("/memories", status_code=201)
def add_memory(new: Memory, user: User, db: Db):
    return _save(db, user, new)


@router.put("/memories/{memory_id}")
def change_memory(memory_id: int, new: Memory, user: User, db: Db):
    return _save(db, user, new, memory_id)


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: int, user: User, db: Db):
    _find_to_change(db, user, memory_id)
    db.execute("DELETE FROM shifu_memories WHERE id = %s", [memory_id])


@router.delete("/memories", status_code=204)
def forget_me(user: User, db: Db):
    """Everything about this person. What holds for everyone stays."""
    db.execute("DELETE FROM shifu_memories WHERE user_id = %s", [user["id"]])


# What Shifu gets and proposes


def for_shifu(db: psycopg.Connection, user: dict) -> str:
    memories = list_memories(db, user)
    lines = []
    for title, shared in (("For everyone here:", True), ("From this person:", False)):
        if mine := [m for m in memories if m["for_everyone"] == shared]:
            lines += [title, *(f"- {m['text']} (number {m['id']})" for m in mine)]
    return "\n".join(["<memory>", *lines, "</memory>"]) if lines else ""


def propose(
    db: psycopg.Connection, user: dict, given: dict, before: list[dict], read_more: bool
) -> tuple[dict | None, str]:
    """A card in the chat. `before` is what this answer has so far, and `read_more` says whether
    Shifu saw anything in it that this person didn't type."""
    if sum(event["type"] == "memory" for event in before) >= MAX_PROPOSED:
        return None, "That is enough for one answer."
    text, number = one_line(given["text"]), given["replaces"]
    if len(text) > MAX_LENGTH:
        return None, f"This is too long. Use at most {MAX_LENGTH} characters, for one fact."
    old = None
    if number:
        old = _find(db, user, number)
        if not old:
            return None, "There is no memory with this number. The numbers are in the <memory> block."
        if old["for_everyone"] and user["role"] != "admin":
            return None, "That one is for everyone, so only an admin can change it."
    elif not text:
        return None, "Give the text to remember, or the number of the memory to forget."
    if any(m["text"].lower() == text.lower() for m in list_memories(db, user)):
        return None, "You already remember this."
    event = {
        "type": "memory",
        "id": uuid.uuid4().hex,
        "text": text,
        "replaces": old and {key: old[key] for key in ("id", "text", "for_everyone")},
        "may_share": user["role"] == "admin",
        "read_more": read_more,
        "state": "open",
    }
    return event, "The person sees this and decides. It is not remembered yet."


def past_memories(earlier: list[dict]) -> list[str]:
    """What the person did with the last ones that Shifu proposed."""
    became = {
        "open": "not decided",
        "saved": "saved, maybe with other words",
        "deleted": "forgotten",
        "refused": "the person doesn't want this. Don't propose it again",
    }
    events = [event for row in earlier for event in row["events"] if event["type"] == "memory"]
    return [
        f"- {event['text'] or 'Forget: ' + event['replaces']['text']}: {became[event['state']]}"
        for event in events[-10:]
    ]


# What the person does with a proposal


def _open(db: psycopg.Connection, user: dict, question: int, proposal: str) -> tuple[list, dict, int]:
    found = db.execute(
        """SELECT events, status, chat_id FROM questions q JOIN chats c ON c.id = chat_id
           WHERE q.id = %s AND c.user_id = %s AND c.workspace_id = %s FOR UPDATE OF q""",
        [question, *mine(user)],
    ).fetchone()
    events = found["events"] if found else []
    event = next((e for e in events if e["type"] == "memory" and e["id"] == proposal), None)
    if not event or found["status"] == "running":
        raise HTTPException(404, "This proposal does not exist any more.")
    if event["state"] != "open":
        raise HTTPException(409, "This was already done.")
    return events, event, found["chat_id"]


def _close(db: psycopg.Connection, question: int, events: list, event: dict, **news) -> dict:
    event |= news
    db.execute("UPDATE questions SET events = %s WHERE id = %s", [Jsonb(events), question])
    return event


def values_in(db: psycopg.Connection, chat: int, text: str) -> list[str]:
    """Which values from the results in this chat are in the text."""
    rows = db.execute("SELECT events FROM questions WHERE chat_id = %s", [chat]).fetchall()
    values = {
        value.strip()
        for row in rows
        for event in row["events"]
        if event["type"] == "result"
        for cells in event["rows"] or []
        for value in cells
        if isinstance(value, str) and 3 <= len(value.strip()) <= MAX_LENGTH
    }
    # People also write 1200.50 as 1,200.5.
    plain = re.sub(r"(?<=\d)[,' \u00a0\u202f](?=\d{3})", "", text).lower()
    found = []
    for value in sorted(values):
        short = re.sub(r"(\.\d*?)0+$", r"\1", value).rstrip(".") if re.fullmatch(r"-?\d+\.\d+", value) else ""
        for way in filter(lambda way: len(way) >= 3, {value.lower(), short}):
            if re.search(rf"(?<!\w){re.escape(way)}(?!\w)", text.lower()) or re.search(
                rf"(?<!\w){re.escape(way)}0*(?!\w)", plain
            ):
                found.append(value)
                break
    return found[:MAX_NAMED]


@router.post("/questions/{question_id}/memories/{proposal_id}/accept")
def accept(question_id: int, proposal_id: str, new: Accepted, user: User, db: Db):
    events, event, chat = _open(db, user, question_id, proposal_id)
    if not event["text"]:
        raise HTTPException(409, "This one is to forget something.")
    if new.for_everyone:
        _owner(user, True)
        if not new.shown_values and (values := values_in(db, chat, new.text)):
            return {"values": values}
    old = event["replaces"]
    if old and not _find(db, user, old["id"]):
        old = None  # Deleted in the meantime, so this is a new one.
    _save(db, user, new, old and old["id"])
    return _close(
        db, question_id, events, event, state="saved", saved=new.text, for_everyone=new.for_everyone
    )


@router.post("/questions/{question_id}/memories/{proposal_id}/forget")
def forget(question_id: int, proposal_id: str, user: User, db: Db):
    events, event, _ = _open(db, user, question_id, proposal_id)
    if event["text"] or not event["replaces"]:
        raise HTTPException(409, "This one is to remember something.")
    if _find(db, user, event["replaces"]["id"]):
        delete_memory(event["replaces"]["id"], user, db)
    return _close(db, question_id, events, event, state="deleted")


@router.post("/questions/{question_id}/memories/{proposal_id}/refuse")
def refuse(question_id: int, proposal_id: str, user: User, db: Db):
    events, event, _ = _open(db, user, question_id, proposal_id)
    return _close(db, question_id, events, event, state="refused")
