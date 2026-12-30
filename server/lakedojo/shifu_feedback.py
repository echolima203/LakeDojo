"""Whether an answer of Shifu was correct, and examples: questions with the SQL that an admin approved.

Chats are private. An admin sees how many answers were correct, and an answer itself only when the person
who got it chose to show it. Shifu gets the examples that look like a question, together with it.
"""

import re
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

from .api import Admin, Db, SignedIn, User, mine, who
from .catalog import visible_schemas
from .connections import CONNECTIONS
from .metrics import try_sql

router = APIRouter(prefix="/api/shifu")

MAX_EXAMPLES = 200
WITH_A_QUESTION = 5
DAYS = 90
Sql = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5_000)]


# Correct or not


class Rating(BaseModel):
    good: bool
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    shared: bool = False
    """Admins may see the question, its SQL and the note."""


def _own_question(db: psycopg.Connection, user: dict, question_id: int) -> None:
    found = db.execute(
        """SELECT q.id FROM questions q JOIN chats c ON c.id = chat_id
           WHERE q.id = %s AND c.user_id = %s AND c.workspace_id = %s AND q.status <> 'running'""",
        [question_id, *mine(user)],
    ).fetchone()
    if not found:
        raise HTTPException(404, "This answer does not exist.")


@router.put("/questions/{question_id}/rating", status_code=204)
def rate(question_id: int, new: Rating, user: User, db: Db):
    _own_question(db, user, question_id)
    db.execute(
        """INSERT INTO shifu_ratings (question_id, good, note, shared, model)
           VALUES (%s, %s, %s, %s, (SELECT model FROM shifu_usage WHERE question_id = %s
                                    ORDER BY used_at DESC LIMIT 1))
           ON CONFLICT (question_id) DO UPDATE SET good = excluded.good, note = excluded.note,
               shared = excluded.shared, rated_at = now()""",
        [question_id, new.good, new.note.replace("\x00", ""), new.shared, question_id],
    )


@router.delete("/questions/{question_id}/rating", status_code=204)
def take_back(question_id: int, user: User, db: Db):
    _own_question(db, user, question_id)
    db.execute("DELETE FROM shifu_ratings WHERE question_id = %s", [question_id])


def sql_of(events: list[dict]) -> str:
    """The last query of an answer that worked."""
    worked = {event["id"] for event in events if event["type"] == "result" and event["status"] == "done"}
    return next((e["sql"] for e in reversed(events) if e["type"] == "sql" and e["id"] in worked), "")


@router.get("/ratings")
def show_ratings(user: Admin, db: Db):
    """Numbers of everyone in this workspace, and what they chose to show."""
    counts = db.execute(
        """SELECT coalesce(r.model, '') AS model, count(*) FILTER (WHERE good) AS good,
               count(*) FILTER (WHERE NOT good) AS wrong
           FROM shifu_ratings r JOIN questions q ON q.id = question_id JOIN chats c ON c.id = chat_id
           WHERE c.workspace_id = %s AND rated_at > now() - make_interval(days => %s)
           GROUP BY 1 ORDER BY count(*) DESC, 1""",
        [user["workspace"], DAYS],
    ).fetchall()
    shown = db.execute(
        """SELECT q.id, q.question, q.events, good, note, rated_at, u.name AS person
           FROM shifu_ratings r JOIN questions q ON q.id = question_id JOIN chats c ON c.id = chat_id
           JOIN users u ON u.id = c.user_id
           WHERE shared AND c.workspace_id = %s ORDER BY rated_at DESC LIMIT 100""",
        [user["workspace"]],
    ).fetchall()
    return {
        "days": DAYS,
        "counts": counts,
        "shown": [
            {key: row[key] for key in ("id", "question", "good", "note", "rated_at", "person")}
            | {"sql": sql_of(row["events"])}
            for row in shown
        ],
    }


# Approved examples


class Example(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    sql: Sql


def list_examples(db: psycopg.Connection, user: dict) -> list[dict]:
    """Those whose tables this person can read."""
    schemas = {schema["name"] for schema in visible_schemas(db, user)}
    connections = {row["name"] for row in db.execute(CONNECTIONS, who(user))}
    examples = db.execute(
        """SELECT e.id, question, sql, reads, u.name AS updated_by, updated_at
           FROM shifu_examples e LEFT JOIN users u ON u.id = e.updated_by ORDER BY e.id DESC"""
    ).fetchall()
    return [
        one
        for one in examples
        if all(read[0] in (schemas if len(read) == 2 else connections) for read in one["reads"])
    ]


@router.get("/examples")
def show_examples(user: User, db: Db):
    return list_examples(db, user)


def _save(state, user: dict, new: Example, example_id: int | None = None) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Only an admin can approve an example, because it counts for everyone.")
    reads, _ = try_sql(state, user, new.sql, "An example")
    values = [new.question.replace("\x00", ""), new.sql.replace("\x00", ""), Jsonb(reads), user["id"]]
    with state.pool.connection() as db:
        if example_id is not None:
            saved = db.execute(
                """UPDATE shifu_examples SET question = %s, sql = %s, reads = %s, updated_by = %s,
                       updated_at = now() WHERE id = %s RETURNING id""",
                [*values, example_id],
            ).fetchone()
        else:
            db.execute("LOCK TABLE shifu_examples IN SHARE ROW EXCLUSIVE MODE")
            if db.execute("SELECT count(*) AS n FROM shifu_examples").fetchone()["n"] >= MAX_EXAMPLES:
                raise HTTPException(409, f"There can't be more than {MAX_EXAMPLES} examples.")
            saved = db.execute(
                """INSERT INTO shifu_examples (question, sql, reads, updated_by) VALUES (%s, %s, %s, %s)
                   RETURNING id""",
                values,
            ).fetchone()
    if not saved:
        raise HTTPException(404, "This example does not exist any more.")
    return saved


@router.post("/examples", status_code=201)
def add_example(new: Example, user: SignedIn, request: Request):
    return _save(request.app.state, user, new)


@router.put("/examples/{example_id}")
def change_example(example_id: int, new: Example, user: SignedIn, request: Request):
    return _save(request.app.state, user, new, example_id)


@router.delete("/examples/{example_id}", status_code=204)
def delete_example(example_id: int, _: Admin, db: Db):
    if not db.execute("DELETE FROM shifu_examples WHERE id = %s RETURNING id", [example_id]).fetchone():
        raise HTTPException(404, "This example does not exist any more.")


def _words(text: str) -> set[str]:
    # Without the end of a word, so that "customers" is like "customer".
    return {word[:6] for word in re.findall(r"\w{3,}", text.lower())}


def _like(asked: set[str], words: set[str]) -> float:
    return len(asked & words) / len(words) if words else 0


def for_shifu(db: psycopg.Connection, user: dict, chosen: list, question: str) -> str:
    """The examples that go with a question. With chosen tables, only those that need no others."""
    allowed = {tuple(part.lower() for part in table) for table in chosen}
    usable = [
        one
        for one in list_examples(db, user)
        if not chosen or all(tuple(part.lower() for part in read) in allowed for read in one["reads"])
    ]
    if len(usable) > WITH_A_QUESTION:
        asked = _words(question)
        likeness = [(_like(asked, _words(one["question"])), one) for one in usable]
        usable = [one for score, one in sorted(likeness, key=lambda pair: -pair[0]) if score]
    lines = []
    for one in usable[:WITH_A_QUESTION]:
        lines += ["<example>", one["question"], "<sql>", one["sql"], "</sql>", "</example>"]
    return "\n".join(["<examples>", *lines, "</examples>"]) if lines else ""
