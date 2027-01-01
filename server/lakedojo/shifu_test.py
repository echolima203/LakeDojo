"""Asks Shifu 20 questions with a known answer, to see how good the chosen model is here.

An admin starts it. The tables are made up, in a schema that only that admin sees and that is
deleted at the end. The questions go to the model that is set up, as any other question.
"""

import logging
import threading
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb

from .api import Admin, Db, SignedIn
from .catalog import open_here, save_note
from .lake import LakeError
from .shifu import NewQuestion, is_ready, model_name, read_settings
from .shifu_questions import ABOUT, COLUMNS, QUESTIONS, SCHEMA, TABLES, rows
from .workspace import run_and_record

router = APIRouter(prefix="/api/shifu/tests")

MARK = "Made-up tables for the test of Shifu. LakeDojo deletes them after the test."
EVERYTHING = " UNION ALL ".join(f"SELECT '{t}', count(*), sum(hash(t)) FROM {SCHEMA}.{t} t" for t in TABLES)
KEEP = 20
WAIT_SECONDS = 600

log = logging.getLogger("lakedojo")


class ShifuTests:
    def __init__(self, state) -> None:
        self.state = state
        self._lock = threading.Lock()
        self._running: int | None = None
        self._stop = threading.Event()

    def start(self, user: dict) -> int:
        with self._lock:
            if self._running is not None:
                raise HTTPException(409, "The test is running already.")
            with self.state.pool.connection() as db:
                settings = read_settings(db)
                if not is_ready(settings):
                    raise HTTPException(409, "Set up Shifu first, on the Shifu page.")
                taken = db.execute("SELECT description FROM schemas WHERE name = %s", [SCHEMA]).fetchone()
                if taken and taken["description"] != MARK:
                    raise HTTPException(409, f"The test needs the name {SCHEMA}, but there is such a schema.")
                test = db.execute(
                    """INSERT INTO shifu_tests (user_id, model, share_values, questions)
                       VALUES (%s, %s, %s, %s) RETURNING id""",
                    [user["id"], model_name(settings), settings["share_values"], len(QUESTIONS)],
                ).fetchone()["id"]
                db.execute(
                    """DELETE FROM shifu_tests WHERE id IN
                       (SELECT id FROM shifu_tests ORDER BY id DESC OFFSET %s)""",
                    [KEEP],
                )
            self._running = test
            self._stop.clear()
        threading.Thread(target=self._work, args=[user, test], daemon=True).start()
        return test

    def stop(self) -> None:
        self._stop.set()

    def _work(self, user: dict, test: int) -> None:
        status, error = "failed", None
        try:
            self._clean()
            self._make_tables(user)
            before = self._rows(user, EVERYTHING)
            for question, check, *beside in QUESTIONS:
                if self._stop.is_set():
                    break
                self._ask(user, test, question, check, beside[0] if beside else None)
            unchanged = sorted(before) == sorted(self._rows(user, EVERYTHING))
            status = "stopped" if self._stop.is_set() else "done"
            error = None if unchanged else "The test tables were changed. That should never happen."
        except (ValueError, LakeError, HTTPException) as problem:
            error = getattr(problem, "detail", None) or str(problem)
        except Exception:
            log.exception("The test of Shifu failed")
            error = "Something went wrong on the server."
        try:
            self._clean()
        except Exception:
            log.exception("Could not delete the tables of the test of Shifu")
        try:
            with self.state.pool.connection() as db:
                db.execute(
                    "UPDATE shifu_tests SET status = %s, error = %s, ended_at = now() WHERE id = %s",
                    [status, error, test],
                )
        except Exception:
            log.exception("Could not save the test of Shifu")
        with self._lock:
            self._running = None

    def _rows(self, user: dict, sql: str) -> list:
        result = run_and_record(self.state, user, uuid.uuid4(), sql, source="shifu")
        if result["status"] != "done":
            raise ValueError(result["error"] or "It was stopped.")
        return result["rows"]

    def _make_tables(self, user: dict) -> None:
        with self.state.pool.connection() as db:
            home = db.execute(
                "INSERT INTO schemas (name, description, owner_id) VALUES (%s, %s, %s) RETURNING id",
                [SCHEMA, MARK, user["id"]],
            ).fetchone()["id"]
            open_here(db, "schema", user, home)
            self.state.lake.create_schema(SCHEMA)
            for table, about in ABOUT.items():
                save_note(db, home, table, about)
        for table, lines in rows().items():
            self._rows(user, f"CREATE TABLE {SCHEMA}.{table} ({COLUMNS[table]})")
            values = ", ".join(
                "(" + ", ".join(f"'{v}'" if isinstance(v, str) else str(v) for v in line) + ")"
                for line in lines
            )
            self._rows(user, f"INSERT INTO {SCHEMA}.{table} VALUES {values}")

    def _clean(self) -> None:
        """Also what a test left that LakeDojo couldn't finish. Only a schema that a test made."""
        lake = self.state.lake
        with self.state.pool.connection() as db:
            home = db.execute(
                "SELECT id FROM schemas WHERE name = %s AND description = %s FOR UPDATE", [SCHEMA, MARK]
            ).fetchone()
            if not home:
                return
            for table in lake.tables(SCHEMA, trash=True):
                lake.drop_table(SCHEMA, table)
            db.execute("DELETE FROM table_trash WHERE schema_id = %s", [home["id"]])
            db.execute("DELETE FROM schemas WHERE id = %s", [home["id"]])
            lake.drop_schema(SCHEMA)

    def _ask(self, user: dict, test: int, question: str, check, beside: dict | None) -> None:
        answers, started = self.state.answers, time.monotonic()
        asked = {"question": question, "tables": [[SCHEMA, table] for table in TABLES]}
        if beside:
            asked["notebook" if "cells" in beside else "code"] = beside
        while True:
            try:
                run = answers.ask(user, NewQuestion.model_validate(asked))
                break
            except HTTPException:
                # The admin can have asked something in the meantime.
                if (
                    self._stop.is_set()
                    or time.monotonic() - started > WAIT_SECONDS
                    or not answers.active(user["id"])
                ):
                    raise
                self._stop.wait(1)
        while run.finished_at is None:
            if self._stop.wait(0.1) or time.monotonic() - started > WAIT_SECONDS:
                answers.stop(run)
                run.stop_asked = True
                time.sleep(0.1)
        events = run.events
        text = "".join(event["text"] for event in events if event["type"] in ("text", "error"))
        problem = None
        try:
            right = events[-1]["status"] == "done" and check(lambda sql: self._rows(user, sql), text, events)
        except (ValueError, SyntaxError) as wrong:
            right, problem = False, str(wrong)
        code = [
            event.get("sql") or event.get("source") for event in events if event["type"] in ("sql", "cell")
        ]
        found = {
            "question": question,
            "right": bool(right),
            "seconds": round(events[-1]["seconds"], 1),
            # Postgres can't store this character.
            "answer": text[:4000].replace("\x00", ""),
            "code": "\n\n".join(filter(None, code))[:4000].replace("\x00", ""),
            "problem": problem,
        }
        with self.state.pool.connection() as db:
            cost = db.execute(
                "SELECT sum(cost) AS cost FROM shifu_usage WHERE question_id = %s", [run.question]
            ).fetchone()["cost"]
            db.execute("DELETE FROM chats WHERE id = %s", [run.chat])
            if self._stop.is_set():
                return  # an answer that was cut off says nothing
            db.execute(
                """UPDATE shifu_tests SET results = results || %s, good = good + %s,
                       cost = CASE WHEN %s::numeric IS NULL THEN cost ELSE coalesce(cost, 0) + %s::numeric END
                   WHERE id = %s""",
                [Jsonb([found]), int(found["right"]), cost, cost, test],
            )


TESTS = """
    SELECT t.id, u.name AS person, model, share_values, started_at, ended_at, status, error, good, questions,
        cost::float8 AS cost, results
    FROM shifu_tests t LEFT JOIN users u ON u.id = user_id"""


@router.get("")
def list_tests(_: Admin, db: Db):
    return db.execute(f"{TESTS} ORDER BY t.id DESC").fetchall()


@router.post("", status_code=202)
def start_test(user: SignedIn, request: Request):
    if user["role"] != "admin":
        raise HTTPException(403, "Only an admin can test Shifu.")
    return {"id": request.app.state.shifu_tests.start(user)}


@router.post("/stop", status_code=204)
def stop_test(_: Admin, request: Request):
    request.app.state.shifu_tests.stop()
