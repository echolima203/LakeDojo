"""Shifu, the assistant: its settings, its chats, and what it may do.

Shifu reads with the rights of the person who asks, only from the tables chosen for the
chat, and it can only run a SELECT. A change is only proposed: table_changes.py makes it when the
person accepts. All of that is checked here, not left to Claude.
"""

import ast
import contextlib
import itertools
import json
import logging
import re
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, ValidationError

from . import (
    ai_models,
    costs,
    metrics,
    other_models,
    packages,
    shifu_connected,
    shifu_feedback,
    shifu_memory,
    views,
    web_access,
)
from .api import Admin, Db, SignedIn, User, mine
from .catalog import visible_schemas
from .cell_check import chart_problem, python_problem, sql_problem
from .charts import Chart
from .claude import DEFAULT_MODEL, MODELS, Exchange, NotReadable, ShifuError, answer, check_key, to_remember
from .lake import Lake, LakeError
from .live import LiveRun, LiveRuns, settled, stream
from .notebook_cells import Cell, CellId, PythonName
from .other_models import Service
from .presentations import CantShow, Outline, fill
from .presentations import check as check_slide
from .runner import DataError
from .shifu_apps import AskedApp, describe_app, propose_app
from .shifu_files import PER_QUESTION, attach, with_contents
from .shifu_pages import Page, look_at
from .shifu_skills import find_skill, instructions_for, skill_by_name, skills_for
from .statement import Statement, understand
from .table_changes import CAN_BE_PROPOSED, PROPOSE_WITH, for_shifu, look, past_changes
from .workspace import run_and_record

router = APIRouter(prefix="/api/shifu")

MAX_QUESTIONS = 40
MAX_LISTED = 300
MAX_DESCRIBED = 20
# How much of a result Claude gets, when sharing values is on.
SHARED_ROWS = 50
SHARED_CELL = 200
# How many characters of a notebook Claude gets with each question.
MAX_NOTEBOOK = 150_000
HIDDEN = "A value in the tables can't be converted or is out of range. The value is hidden."

log = logging.getLogger("lakedojo")

Tables = list[tuple[str, str]]
Chosen = list[tuple[str, str] | tuple[str, str, str]]
"""Those with three parts are in a connected database."""


# Settings


class OtherModel(BaseModel):
    address: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^https?://[^\s/?#@]+[^\s?#@]*$"),
    ]
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    key: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    """Left out to keep the current one. That only works for the same address."""
    images: bool = False


class Settings(BaseModel):
    service: Literal["claude", "other"] = "claude"
    other: OtherModel | None = None
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    """Left out to keep the current one."""
    model: Literal[*MODELS]
    share_values: bool
    files: bool = True
    connected: bool = True
    paid_queries: Annotated[int, Field(ge=1, le=100)] | None = None
    """How many queries on Databricks one answer may make."""


CHOICES = ("share_values", "files", "connected", "paid_queries")


def read_settings(db: psycopg.Connection) -> dict:
    row = db.execute("SELECT * FROM shifu_settings").fetchone()
    return row or {
        "service": "claude", "claude_key": None, "model": DEFAULT_MODEL, "share_values": False, "files": True,
        "connected": True, "paid_queries": None,
        "other_address": None, "other_model": None, "other_key": None, "other_images": False,
    }  # fmt: skip


def lock_old_key(state) -> None:
    """Before step 17 of the database, this key was stored as it is."""
    with state.pool.connection() as db:
        row = db.execute("SELECT api_key FROM shifu_settings WHERE api_key IS NOT NULL FOR UPDATE").fetchone()
        if row:
            db.execute(
                "UPDATE shifu_settings SET claude_key = %s, api_key = NULL",
                [state.vault.lock(row["api_key"])],
            )


def is_ready(settings: dict) -> bool:
    return bool(settings["claude_key"] if settings["service"] == "claude" else settings["other_address"])


def model_name(settings: dict) -> str:
    if settings["service"] == "claude":
        return MODELS.get(settings["model"], settings["model"])
    return settings["other_model"]


def other_service(state, settings: dict) -> Service:
    key = settings["other_key"]
    return Service(
        settings["other_address"],
        settings["other_model"],
        state.vault.unlock(key) if key else None,
        settings["other_images"],
    )


@router.get("/status")
def status(user: User, db: Db):
    settings = read_settings(db)
    claude = settings["service"] == "claude"
    return {
        "ready": is_ready(settings),
        "model": model_name(settings),
        "sent_to": "Anthropic" if claude else (settings["other_address"] or "//").split("/")[2],
        "share_values": settings["share_values"],
        "files": settings["files"],
        "approves": user["role"] == "admin",
        "reads": {"pdf": claude, "images": claude or settings["other_images"]},
    }


@router.get("/settings")
def show_settings(_: Admin, db: Db, request: Request):
    state, settings = request.app.state, read_settings(db)
    key = None
    if settings["claude_key"]:
        with contextlib.suppress(LakeError):
            key = state.vault.unlock(settings["claude_key"])
    used = db.execute(
        """SELECT count(DISTINCT question_id) AS questions, coalesce(sum(cost), 0)::float8 AS cost
           FROM shifu_usage WHERE used_at >= date_trunc('month', now())"""
    ).fetchone()
    # The keys themselves never leave the server again.
    return {
        **{name: settings[name] for name in ("service", "model", *CHOICES)},
        "key_ends_with": key[-4:] if key else None,
        "other": {
            "address": settings["other_address"],
            "model": settings["other_model"],
            "has_key": settings["other_key"] is not None,
            "images": settings["other_images"],
        },
        "models": MODELS,
        "this_month": used,
    }


@router.put("/settings", status_code=204)
def change_settings(new: Settings, _: Admin, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        now = read_settings(db)
    changes = {name: getattr(new, name) for name in ("service", *CHOICES)}
    try:
        if new.service == "claude":
            key = new.api_key or (now["claude_key"] and state.vault.unlock(now["claude_key"]))
            if not key:
                raise HTTPException(422, "Enter a Claude API key.")
            check_key(key, new.model)
            changes |= {"claude_key": state.vault.lock(key), "model": new.model}
        else:
            if not new.other:
                raise HTTPException(422, "Enter the address and the model.")
            locked = state.vault.lock(new.other.key) if new.other.key else None
            # A key must not go to another service than the one it belongs to.
            if not locked and new.other.address == now["other_address"]:
                locked = now["other_key"]
            changes |= {
                "other_address": new.other.address,
                "other_model": new.other.model,
                "other_key": locked,
                "other_images": new.other.images,
            }
            other_models.check(other_service(state, changes))
    except (ShifuError, LakeError) as problem:
        raise HTTPException(422, str(problem)) from None
    row = now | changes
    names = [name for name in row if name != "only_row"]
    with state.pool.connection() as db:
        db.execute(
            f"""INSERT INTO shifu_settings ({", ".join(names)}) VALUES ({", ".join(["%s"] * len(names))})
                ON CONFLICT (only_row) DO UPDATE SET {", ".join(f"{n} = excluded.{n}" for n in names)}""",
            [row[name] for name in names],
        )


@router.delete("/settings/key", status_code=204)
def turn_off(_: Admin, db: Db):
    db.execute("UPDATE shifu_settings SET claude_key = NULL, other_address = NULL, other_key = NULL")


# Chats


class Code(BaseModel):
    """The code in the editor that the question is about."""

    language: Literal["sql", "python", "rust"]
    source: Annotated[str, StringConstraints(max_length=50_000)]
    error: Annotated[str, StringConstraints(max_length=5_000)] = ""


class AskedCell(Cell):
    error: Annotated[str, StringConstraints(max_length=5_000)] = ""
    result: Annotated[str, StringConstraints(max_length=5_000)] = ""
    """Whether it ran, and the columns that came out. No values."""


class AskedNotebook(BaseModel):
    """The notebook beside the chat, as it is on the page. The values of the results are left out."""

    cells: Annotated[list[AskedCell], Field(max_length=2_000)]
    selected: CellId | None = None
    decided: Annotated[
        dict[Annotated[str, StringConstraints(max_length=40)], Literal["accepted", "rejected", "undone"]],
        Field(max_length=500),
    ] = {}
    """What the person did with proposals, by the id of each."""


class NewQuestion(BaseModel):
    chat_id: int | None = None
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000)]
    tables: Chosen = []
    """Empty for every table the person can read."""
    code: Code | None = None
    notebook: AskedNotebook | None = None
    app: AskedApp | None = None
    page: Annotated[str, StringConstraints(max_length=300)] = ""
    """The address of the page beside the chat, when it is not an editor."""
    files: Annotated[list[uuid.UUID], Field(max_length=PER_QUESTION)] = []
    skill: int | None = None
    """A skill that the person chose for this question."""


class Answer(LiveRun):
    def __init__(self, user: dict, chat: int, tables: Tables, settings: dict) -> None:
        super().__init__(user)
        self.chat, self.chosen, self.settings = chat, tables, settings
        self.question: int | None = None
        self.exchange: Exchange | None = None
        self.sql_run: uuid.UUID | None = None
        self.notebook: AskedNotebook | None = None
        self.app: AskedApp | None = None
        self.short_question: dict = {}
        """The question as it is remembered, without the notebook, the app and what the page showed."""
        self.about: dict | None = None
        self.taught = ""
        self.words = ""
        """What this chat is about, to see which rules and tools it needs."""
        self.files = False
        self.connected = shifu_connected.Connected()
        self.added: dict[int, list[str]] = {}
        """The cells proposed so far, by the number of the cell they come after."""
        self.refused = 0
        """How many proposed cells could not work."""

    @property
    def read_more(self) -> bool:
        """Whether Shifu saw more for this answer than what the person typed."""
        looked = any(event["type"] in ("looked", "result") for event in self.events)
        return looked or self.files or bool(self.about)


def find_chat(db: psycopg.Connection, user: dict, chat_id: int) -> dict:
    chat = db.execute(
        "SELECT id, title, tables FROM chats WHERE id = %s AND user_id = %s AND workspace_id = %s",
        [chat_id, *mine(user)],
    ).fetchone()
    if not chat:
        raise HTTPException(404, "This chat does not exist.")
    return chat


class Answers(LiveRuns[Answer]):
    def __init__(self, state) -> None:
        super().__init__()
        self.state = state

    def ask(self, user: dict, new: NewQuestion) -> Answer:
        with self.state.pool.connection() as db:
            settings = read_settings(db)
            if not is_ready(settings):
                raise HTTPException(409, "Shifu is not set up yet. An admin can do that on the Shifu page.")
            if self.active(user["id"]):
                raise HTTPException(409, "Shifu is still answering your last question.")
            earlier = []
            if new.chat_id is not None:
                find_chat(db, user, new.chat_id)
                earlier = db.execute(
                    """SELECT question, skill, messages, shared_values, events FROM questions
                       WHERE chat_id = %s ORDER BY id""",
                    [new.chat_id],
                ).fetchall()
            if len(earlier) >= MAX_QUESTIONS:
                raise HTTPException(409, "This chat has become very long. Start a new one.")
            if not settings["share_values"] and any(row["shared_values"] for row in earlier):
                raise HTTPException(
                    409, "This chat holds values from tables, and sharing them is now off. Start a new chat."
                )
            skill = find_skill(db, user, new.skill) if new.skill is not None else None
            taught, skills = instructions_for(db, user), skills_for(db, user)
            memory = shifu_memory.for_shifu(db, user)
            examples = shifu_feedback.for_shifu(db, user, new.tables, new.question)
            told = "\n".join(
                filter(None, [taught, skills, memory, metrics.for_shifu(db, user, new.tables), examples])
            )
            connected = shifu_connected.for_question(db, user, new.tables, settings)
        own = [table for table in new.tables if len(table) == 2]
        tables = readable_tables(self.state, user, own) if own or not new.tables else []
        others = shifu_connected.listed(self.state, user, connected)
        page = look_at(self.state, user, new.page)
        about = asked_about(new, page)
        whole = to_ask(new, tables, settings["share_values"], page, skill, others=others)
        asked = with_files(new, self._around(user, new, earlier) + whole)
        # Smaller models repeat what they said wrong before, so they don't get a long chat as a whole.
        recent = [row["messages"] for row in earlier]
        if settings["service"] != "claude":
            recent = [
                without_steps(row) if left > WHOLE else without_mistakes(row)
                for left, row in zip(range(len(recent), 0, -1), recent, strict=True)
            ][-RECENT:]
        messages = [message for row in recent for message in row]
        with self.state.pool.connection() as db:
            chat_id = new.chat_id
            if chat_id is None:
                chat_id = db.execute(
                    "INSERT INTO chats (user_id, workspace_id, title) VALUES (%s, %s, %s) RETURNING id",
                    [*mine(user), " ".join(new.question.split())[:80]],
                ).fetchone()["id"]
            db.execute(
                "UPDATE chats SET tables = %s, updated_at = now() WHERE id = %s", [Jsonb(new.tables), chat_id]
            )
            run = Answer(user, chat_id, [(t["schema"], t["name"]) for t in tables], settings)
            run.about, run.taught, run.files = about, told, bool(new.files)
            run.words = "\n".join([taught, memory, new.question, *words_of(earlier)])
            if new.code:
                run.words += f"\n{new.code.language}"
            used = {row["skill"] for row in earlier if row["skill"]}
            used |= {e["name"] for row in earlier for e in row["events"] if e["type"] == "skill"}
            for one in [skill, *(skill_by_name(db, user, name) for name in sorted(used))]:
                if one:
                    run.words += f"\n{one['name']}\n{one['steps']}"
            run.notebook, run.app, run.connected = new.notebook, new.app, connected
            short = to_ask(new, tables, settings["share_values"], page, skill, whole=False, others=others)
            run.short_question = with_files(new, short)
            run.question = db.execute(
                """INSERT INTO questions (chat_id, question, code, shared_values, messages, skill)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                [
                    chat_id,
                    new.question.replace("\x00", ""),
                    Jsonb(about) if about else None,
                    settings["share_values"],
                    Jsonb([]),
                    skill and skill["name"],
                ],
            ).fetchone()["id"]
            if new.files:
                if not settings["files"]:
                    raise HTTPException(403, "An admin has turned off files for Shifu.")
                attach(db, user, chat_id, run.question, new.files)
            run.exchange = Exchange(with_contents(db, user, [*messages, asked]))
        self.launch(run, self._work, lambda _: True, "Shifu is still answering your last question.")
        return run

    def _around(self, user: dict, new: NewQuestion, earlier: list[dict]) -> str:
        """What is only true at this moment, so it is not remembered with the question."""
        with self.state.pool.connection() as db:
            schemas = [s["name"] for s in visible_schemas(db, user) if s["access"] != "read"]
            limits = packages.for_shifu(db)
            web = [web_access.for_shifu(db), web_access.apps_for_shifu(db), ai_models.for_shifu(db)]
        if new.tables:
            # Shifu doesn't hear of anything else then.
            schemas = [
                name for name in schemas if name in {table[0] for table in new.tables if len(table) == 2}
            ]
        lines = [
            f"The person can make and change tables in these schemas: {', '.join(schemas)}."
            if schemas
            else "The person can't make or change tables in the schemas that you know of."
        ]
        lines += web
        if limits:
            lines.append(limits)
        if changes := past_changes(earlier):
            lines += ["What became of the changes that you proposed before:", *changes]
        if memories := shifu_memory.past_memories(earlier):
            lines += ["What became of what you proposed to remember:", *memories]
        if new.notebook:
            lines += what_became(new.notebook, earlier)
            lines += still_failing(new.notebook, earlier)
        return "\n".join(["<now>", *lines, "</now>", ""])

    def stop(self, run: Answer) -> None:
        run.stop_asked = True
        if run.sql_run:
            self.state.runner.stop(run.sql_run, run.user["id"])

    def _work(self, run: Answer) -> None:
        started, status = time.monotonic(), "failed"
        try:
            rest = (
                run.exchange,
                lambda name, given: self._use_tool(run, name, given),
                lambda: run.stop_asked,
                run.taught,
            )
            if run.settings["service"] == "claude":
                pieces = answer(
                    self.state.vault.unlock(run.settings["claude_key"]), run.settings["model"], *rest
                )
            else:
                pieces = other_models.answer(
                    other_service(self.state, run.settings), *rest, without=lambda: useless(run)
                )
            for text in pieces:
                run.events.append({"type": "text", "text": text})
            status = "stopped" if run.stop_asked else "done"
        except NotReadable as problem:
            run.events.append({"type": "error", "text": str(problem)})
            # Otherwise this file would also stop every later question in this chat.
            run.short_question = without_files(run.short_question)
        except (ShifuError, LakeError) as problem:
            run.events.append({"type": "error", "text": str(problem)})
        except Exception:
            log.exception("Shifu failed")
            run.events.append({"type": "error", "text": "Something went wrong on the server."})
        try:
            with self.state.pool.connection() as db:
                costs.record(db, run.user, run.question, run.exchange.usage)
            self._save(run, status)
        except Exception:
            log.exception("Could not save Shifu's answer")
        run.end(status, time.monotonic() - started)

    def _save(self, run: Answer, status: str) -> None:
        added = run.exchange.new
        if status != "done":
            # Claude needs a complete exchange, so an unfinished one is summed up.
            added = [{"role": "assistant", "content": "(This answer was not finished.)"}]
        with self.state.pool.connection() as db:
            db.execute(
                """UPDATE questions SET status = %s, events = %s, messages = %s,
                       input_tokens = %s, output_tokens = %s WHERE id = %s""",
                [
                    status,
                    Jsonb(settled(run.events)),
                    Jsonb(without_nulls(to_remember([run.short_question, *added]))),
                    sum(used.input + used.cache_read + used.cache_write for used in run.exchange.usage),
                    sum(used.output for used in run.exchange.usage),
                    run.question,
                ],
            )

    # What Claude can do

    def _use_tool(self, run: Answer, name: str, given: dict) -> tuple[str, bool]:
        try:
            if name == "describe_tables":
                return self._describe(run, given["tables"]), True
            if name == "find_tables":
                own = [".".join(table) for table in run.chosen]
                return shifu_connected.find(self.state, run.user, run.connected, own, given["words"]), True
            if name == "run_sql":
                return self._run_sql(run, given["title"], given["sql"], chosen_chart(given))
            if name in ("add_cell", "change_cell"):
                said, worked = propose_cell(self.state, run, name, given)
                run.refused += not worked
                if not worked and run.refused >= MAX_REFUSED:
                    said += " Don't try again in this answer. Tell the person plainly what doesn't work."
                return said, worked
            if name == "propose_app":
                with self.state.pool.connection() as db:
                    web = web_access.read_settings(db, "apps")
                proposal, said = propose_app(run.app, given, web)
                if proposal:
                    run.events.append(proposal)
                return said, proposal is not None
            if name == "use_skill":
                return self._use_skill(run, given["name"])
            if name == "propose_memory":
                return self._propose_memory(run, given)
            if name == "propose_presentation":
                return self._propose_presentation(run, given)
            if name == "propose_table_change":
                return self._propose_change(run, given["title"], given["sql"])
        except (LakeError, HTTPException) as problem:
            if isinstance(problem, DataError) and not run.settings["share_values"]:
                return HIDDEN, False
            return getattr(problem, "detail", None) or str(problem), False
        return "There is no such tool.", False

    def _describe(self, run: Answer, names: list[str]) -> str:
        # The rights are read again, because an answer can take a while.
        tables = readable_tables(self.state, run.user, run.chosen) if run.chosen else []
        usable = {f"{table['schema']}.{table['name']}": table for table in tables}
        found = [name for name in dict.fromkeys(n.lower() for n in names) if name in usable][:MAX_DESCRIBED]
        if found:
            run.events.append({"type": "looked", "tables": found})
        parts = []
        for name in found:
            table = usable[name]
            columns = views.columns_of(self.state, table["schema"], table["name"])
            lines = [f"{name}{': ' + table['description'] if table['description'] else ''}"]
            parts.append("\n".join(lines + [f"  {c['name']} ({c['type']})" for c in columns]))
        others = []
        for name in [name for name in names if name.lower() not in found][:MAX_DESCRIBED]:
            if about := shifu_connected.describe(self.state, run.user, run.connected, name):
                others.append(name)
                parts.append(about)
        if others:
            run.events.append({"type": "looked", "tables": others})
        if missing := [name for name in names if name.lower() not in found and name not in others]:
            parts.append(f"Not among the tables you can use: {', '.join(missing)}")
        return "\n\n".join(parts)

    def _run_sql(self, run: Answer, title: str, sql: str, chart: dict | None) -> tuple[str, bool]:
        check_query(self.state, run, sql)
        run.sql_run = uuid.uuid4()
        event = {"type": "sql", "id": str(run.sql_run), "title": title, "sql": sql}
        run.events.append(event | ({"chart": chart} if chart else {}))
        if run.stop_asked:
            return "Stopped by the person.", False
        result = run_and_record(self.state, run.user, run.sql_run, sql, source="shifu")
        run.events.append(
            {
                "type": "result",
                "id": str(run.sql_run),
                **{k: result[k] for k in ("status", "error", "columns", "rows", "row_count", "more")},
            }
        )
        run.sql_run = None
        said, worked = for_claude(result, run.settings["share_values"])
        if worked and chart and (problem := chart_problem(chart, result["columns"])):
            said += f"\nBut the chart can't be drawn. {problem}"
        return said, worked

    def _use_skill(self, run: Answer, name: str) -> tuple[str, bool]:
        with self.state.pool.connection() as db:
            skill = skill_by_name(db, run.user, name)
        if not skill:
            return "There is no such skill.", False
        run.events.append({"type": "skill", "name": skill["name"]})
        run.words += f"\n{skill['steps']}"
        return skill["steps"], True

    def _propose_memory(self, run: Answer, given: dict) -> tuple[str, bool]:
        with self.state.pool.connection() as db:
            event, said = shifu_memory.propose(db, run.user, given, run.events, run.read_more)
        if event:
            run.events.append(event)
        return said, event is not None

    def _propose_change(self, run: Answer, title: str, sql: str) -> tuple[str, bool]:
        statement = understand(sql)
        if statement.kind not in CAN_BE_PROPOSED:
            raise LakeError(PROPOSE_WITH)
        used = set(statement.reads)
        if statement.kind not in ("select", "create", "create_view") and views.version(
            self.state, *statement.target
        ):
            used.add(statement.target)
        if outside := sorted(".".join(table) for table in used - set(run.chosen)):
            raise LakeError(f"Not among the tables you can use: {', '.join(outside)}")
        views.attach(self.state, run.user, statement)
        run.connected.check(statement)
        try:
            change = look(self.state, run.user, sql, lambda run_id: setattr(run, "sql_run", run_id))
        finally:
            run.sql_run = None
        run.events.append({"type": "change", "id": uuid.uuid4().hex, "title": title, **change})
        return for_shifu(change), True

    def _propose_presentation(self, run: Answer, given: dict) -> tuple[str, bool]:
        """Tries every query, so that the person only sees an outline that works."""
        try:
            outline = Outline.model_validate(given)
        except ValidationError as problem:
            return f"This is not a complete presentation: {problem.errors(include_url=False)}", False
        problems, slides = [], []
        for number, slide in enumerate(outline.slides, 1):
            if run.stop_asked:
                return "Stopped by the person.", False
            try:
                result = None
                if slide.sql.strip():
                    if check_query(self.state, run, slide.sql).params:
                        raise LakeError("Fill in the parameters. A slide can't have any.")
                    run.sql_run = uuid.uuid4()
                    result = run_and_record(self.state, run.user, run.sql_run, slide.sql, source="shifu")
                    if result["status"] != "done":
                        raise LakeError(for_claude(result, run.settings["share_values"])[0])
                check_slide(slide, result)
            except (LakeError, CantShow) as problem:
                problems.append(f"Slide {number}: {problem}")
                continue
            finally:
                run.sql_run = None
            slides.append(
                {
                    "title": fill(slide.title, result),
                    "text": [fill(text, result) for text in slide.text],
                    "show": slide.show,
                    "sql": slide.sql,
                }
            )
        if problems:
            return "\n".join(["The person has not seen this yet. Correct it:", *problems]), False
        run.events.append(
            {
                "type": "presentation",
                "id": uuid.uuid4().hex,
                "title": outline.title,
                "slides": slides,
                "outline": outline.model_dump(),
            }
        )
        return "The person sees the outline and can now have the file made. It is not made yet.", True


def check_query(state, run: Answer, sql: str) -> Statement:
    statement = understand(sql)
    if statement.kind != "select":
        raise LakeError("You can only run a SELECT. Propose a change with propose_table_change.")
    if outside := sorted(".".join(table) for table in statement.reads - set(run.chosen)):
        raise LakeError(f"Not among the tables you can use: {', '.join(outside)}")
    views.attach(state, run.user, statement)
    run.connected.check(statement)
    return statement


def chosen_chart(given: dict) -> dict | None:
    try:
        return Chart.model_validate(given["chart"]).model_dump() if given.get("chart") else None
    except ValidationError as problem:
        raise LakeError(f"This chart is not right: {problem.errors(include_url=False)}") from None


# In the languages that people are likely to use, and "PowerPoint" in all of them.
SLIDES = re.compile(
    r"power ?point|pptx|\bpr[eéäæ][sz][ei]nt[aá]|\bslide|\bdiapo|\bfoli[ea]|\bdeck\b|презентац", re.IGNORECASE
)
RUST = re.compile(r"\brust\b", re.IGNORECASE)
WHOLE = 3
"""How many of those it gets as they were. Of the others only what was asked and said."""
RECENT = 12
"""How many earlier questions of a chat another model than Claude gets."""
MAX_REFUSED = 4

PROPOSED = "The person sees this in the notebook and can accept it. Nothing has changed yet."


def useless(run: Answer) -> frozenset[str]:
    """The tools that can't do anything for this question."""
    gone = set()
    if not run.notebook:
        gone |= {"add_cell", "change_cell"}
    elif not run.app:
        gone.add("propose_app")
    if not run.connected.kinds:
        gone.add("connected")
        if len(run.chosen) <= MAX_LISTED:
            gone.add("find_tables")
    if "<metrics>" not in run.taught:
        gone.add("metrics")
    if "<examples>" not in run.taught:
        gone.add("examples")
    if "<memory>" not in run.taught:
        gone.add("memories")
    if "<skills>" not in run.taught:
        gone.add("use_skill")
    if not RUST.search(run.words) and not (
        run.notebook and any(cell.type == "rust" for cell in run.notebook.cells)
    ):
        gone.add("rust")
    if not SLIDES.search(run.words):
        gone.add("propose_presentation")
    return frozenset(gone)


def propose_cell(state, run: Answer, tool: str, given: dict) -> tuple[str, bool]:
    """Shows a new or changed cell in the chat. Only the person can put it in the notebook."""
    if not run.notebook:
        return "No notebook is open beside this chat. Put the code in your answer instead.", False
    cells, number = run.notebook.cells, given["cell"]
    if not (0 if tool == "add_cell" else 1) <= number <= len(cells):
        return f"There is no cell {number}.", False
    cell = cells[number - 1] if tool == "change_cell" else None
    if cell and cell.id not in within_limit(run.notebook):
        return "You have not seen this cell, so you can't change it.", False
    source = given["source"]
    if cell and not source.strip():
        source = cell.source
    said = given.get("type") or (cell.type if cell else "sql")
    language = language_of(source, said)
    if language == "python" and (problem := reads_tables(source, run.chosen)):
        return problem, False
    chart = chosen_chart(given) if language == "sql" else None
    shown = cell.chart.model_dump() if cell and cell.chart else None
    if cell and (language, source) == (cell.type, cell.source) and (not chart or chart == shown):
        return (
            f"Cell {number} is already exactly like this, so this changes nothing. Don't propose it "
            "again. If it has an error, find another cause or explain what the person can do. If they "
            "don't see a result, they have to run the cell.",
            False,
        )
    if problem := cell_problem(state, run, cell, language, source, chart or shown):
        return f"The person has not seen this, because it can't work. {problem}", False
    proposal = {"type": "cell", "id": uuid.uuid4().hex, "number": number, "source": source}
    proposal |= {"language": language} | ({"chart": chart} if chart else {})
    taken = [c.name for c in cells if c.type == "sql"] + [
        e["name"] for e in run.events if e["type"] == "cell"
    ]
    free = (f"df{n}" if n > 1 else "df" for n in itertools.count(1))
    unused = next(name for name in free if name not in taken) if language == "sql" else ""

    if cell:
        proposal |= {"cell": cell.id, "after": None, "name": cell.name}
        if language != cell.type:
            proposal |= {"was": cell.type, "name": unused}
        run.events.append(proposal)
        return (
            f"{PROPOSED} It is about cell {number}{f', as a {language} cell' if 'was' in proposal else ''}.",
            True,
        )

    name = given.get("result_name") or ""
    if language != "sql":
        name = ""
    elif said != "sql":
        name = unused
    else:
        try:
            TypeAdapter(PythonName).validate_python(name)
        except ValidationError:
            return f"{name} is not a valid Python name.", False
        if not name or name in taken:
            return "Give the result a name that no other cell uses.", False
    # Cells for the same place stay in the order in which they were proposed.
    before = run.added.setdefault(number, [cells[number - 1].id] if number else [])
    proposal |= {"cell": uuid.uuid4().hex[:12], "after": before[::-1], "name": name}
    before.append(proposal["cell"])
    run.events.append(proposal)
    where = f"after cell {number}" if number else "at the top"
    return f'{PROPOSED} It comes {where} and has no number yet, so call it "the new cell".', True


def cell_problem(
    state, run: Answer, cell: AskedCell | None, language: str, source: str, chart: dict | None
) -> str | None:
    """Why this cell can't work, as far as can be seen without running it."""
    others = [other for other in run.notebook.cells if other is not cell]
    proposed = [event for event in run.events if event["type"] == "cell"]
    sources = {
        kind: [other.source for other in others if other.type == kind]
        + [event["source"] for event in proposed if event["language"] == kind]
        for kind in ("sql", "python")
    }
    if language == "sql":
        return sql_problem(state, run.user, source, chart, set(run.chosen), sources["sql"])
    if language == "python":
        names = [other.name for other in others if other.type == "sql" and other.name]
        names += [event["name"] for event in proposed if event["name"]]
        with state.pool.connection() as db:
            can_install = packages.read_settings(db)["allow"] != "none"
        return python_problem(source, sources["python"], names, can_install)
    return None


def what_became(notebook: AskedNotebook, earlier: list[dict]) -> list[str]:
    """What the person did with the cells that Shifu proposed lately. It can't see that by itself."""
    asked = [[e for e in row["events"] if e["type"] == "cell"] for row in earlier]
    places = {cell.id: (number, cell) for number, cell in enumerate(notebook.cells, 1)}
    lines = []
    for event in [event for events in [e for e in asked if e][-3:] for event in events]:
        chart = event.get("chart")
        what = f"{event['language']} cell{f', shown as {chart["type"]}' if chart else ''}"
        how = notebook.decided.get(event["id"])
        number, cell = places.get(event["cell"], (None, None))
        name = f"cell {number}" if number else "the new cell"
        if cell and holds(cell, event):
            became = f"accepted. It is {name} now."
        elif how == "accepted":
            became = f"accepted, but {name} was {'changed' if cell else 'deleted'} after that."
        elif how == "undone":
            became = f"accepted and then undone, so it is not in {name}."
        else:
            start = "not used" if how == "rejected" else "not there"
            became = f"{start}, so {name} doesn't have it." if cell else f"{start}, so there is no such cell."
        about = "A new" if event["after"] is not None else f"Change to {name}, as a"
        lines.append(f"- {about} {what}: {became}")
    return ["What became of the cells that you proposed lately:", *lines] if lines else []


def holds(cell: AskedCell, event: dict) -> bool:
    """The cell is as it was proposed."""
    if (cell.type, cell.source) != (event["language"], event["source"]):
        return False
    chart = event.get("chart")
    return not chart or cell.chart == Chart.model_validate(chart)


def language_of(source: str, said: str) -> str:
    """SQL in a Python cell, or the other way round, only gives an error. So it gets the right kind."""
    if said not in ("sql", "python"):
        return said
    # Lines such as %pip install are not Python itself.
    code = "\n".join("" if line.lstrip().startswith(("%", "!")) else line for line in source.split("\n"))
    try:
        ast.parse(code)
        is_python = bool(code.strip())
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        is_python = False
    try:
        understand(source)
        is_sql = True
    except LakeError:
        is_sql = False
    if is_python != is_sql:
        return "python" if is_python else "sql"
    # SQL with a mistake in it is still SQL.
    return "sql" if not is_python and re.match(r"(?i)\s*(select|with\s+\w+\s+as)\b", source) else said


def still_failing(notebook: AskedNotebook, earlier: list[dict]) -> list[str]:
    """Without this, a model can propose the same thing again and again."""
    proposed = [e for row in earlier for e in row["events"] if e["type"] == "cell"]
    return [
        f"You wrote cell {number} as it is now. The person accepted and ran it, and it gave the error that "
        "you see there, so it didn't help. Look for another cause, such as the type of the cell or a SQL "
        "cell before it that has not run yet. Propose something that is really different, or explain what "
        "the person can do by hand."
        for number, cell in enumerate(notebook.cells, 1)
        if cell.error
        and any(
            (e["cell"], e["source"], e["language"]) == (cell.id, cell.source, cell.type) for e in proposed
        )
    ]


def reads_tables(source: str, tables: Tables) -> str | None:
    """Python can't reach the tables, but models often write it as if it could."""
    if not re.search(r"\b(duckdb|spark|read_sql\w*|sqlalchemy|psycopg\w*|sqlite3)\b", source):
        return None
    used = next(
        (f"{s}.{t}" for s, t in tables if re.search(rf"\b{re.escape(s)}\.{re.escape(t)}\b", source)), None
    )
    return used and (
        f"This can't work: Python has no access to {used}, also not with duckdb or spark. Read it in a SQL "
        "cell, and use the DataFrame with the result_name of that cell in Python. For a chart or a map, a "
        "SQL cell with a chart is enough, without Python."
    )


def within_limit(notebook: AskedNotebook) -> set[str]:
    """The cells that Claude gets. In a very long notebook, those near the selected one."""
    cells = notebook.cells
    here = next((i for i, cell in enumerate(cells) if cell.id == notebook.selected), len(cells) - 1)
    kept, size = set(), 0
    for _, cell in sorted(enumerate(cells), key=lambda item: abs(item[0] - here)):
        size += len(cell.source)
        if size > MAX_NOTEBOOK and kept:
            break
        kept.add(cell.id)
    return kept


def asked_about(new: NewQuestion, page: Page | None = None) -> dict | None:
    """What the chat shows with the question."""
    if new.notebook:
        selected = [i for i, cell in enumerate(new.notebook.cells, 1) if cell.id == new.notebook.selected]
        return {"cells": len(new.notebook.cells), "selected": selected[0] if selected else None}
    if new.code:
        return new.code.model_dump()
    return {"page": page.title} if page else None


def readable_tables(state, user: dict, chosen: Tables) -> list[dict]:
    """The chosen tables that the person can read now, or all of them when none are chosen."""
    with state.pool.connection() as db:
        schemas = [schema["name"] for schema in visible_schemas(db, user)]
        notes = {
            (row["schema"], row["table_name"]): row["description"]
            for row in db.execute(
                """SELECT s.name AS schema, table_name, n.description
                   FROM table_notes n JOIN schemas s ON s.id = schema_id"""
            )
        }
        have_views = views.names_in(db, schemas)
    wanted = {(schema.lower(), table.lower()) for schema, table in chosen}
    if wanted:
        schemas = [schema for schema in schemas if schema in {s for s, _ in wanted}]
    lake: Lake = state.lake
    return [
        {
            "schema": schema,
            "name": table,
            "description": notes.get((schema, table), ""),
            "view": table in have_views.get(schema, []),
        }
        for schema in schemas
        for table in sorted([*lake.tables(schema), *have_views.get(schema, [])])
        if not wanted or (schema, table) in wanted
    ]


def to_ask(
    new: NewQuestion,
    tables: list[dict],
    share_values: bool,
    page: Page | None = None,
    skill: dict | None = None,
    whole: bool = True,
    others: Sequence[str] = (),
) -> str:
    """The question with what Claude needs to know around it."""
    listed = [
        f"- {t['schema']}.{t['name']}"
        + (" (view)" if t["view"] else "")
        + (f": {t['description']}" if t["description"] else "")
        for t in tables[:MAX_LISTED]
    ]
    if len(tables) > MAX_LISTED:
        listed.append(f"- and {len(tables) - MAX_LISTED} more. Ask the person to choose the tables.")
    values = (
        f"You see the first {SHARED_ROWS} rows of each result."
        if share_values
        else "Values from the tables are hidden from you. You see only the columns and the number of rows."
    )
    # In a later question, the list of that moment stands there. This one would only come again and again.
    parts = [
        "<workspace>",
        f"Today is {datetime.now(UTC):%A %d %B %Y}. {values}",
        "Tables:" if listed else "There are no tables that you can use here.",
        *listed,
        *others,
        "</workspace>",
    ]
    if not whole:
        parts = []
    if page:
        parts.append(f"The person has this page open: {page.title}")
        if page.lines:
            parts += ["<page>", *page.lines, "</page>"] if whole else ["(What it showed then is left out.)"]
    if code := new.code:
        if code.source.strip():
            parts += [f'<code language="{code.language}">', code.source, "</code>"]
        else:
            parts.append(f"The person is in an empty {code.language} editor.")
        if code.error:
            parts += ["<error>", code.error, "</error>"]
    if new.notebook:
        parts += describe_notebook(new.notebook) if whole else ["(The notebook as it was then is left out.)"]
        if selected := asked_about(new)["selected"]:
            parts.append(f"The person has selected cell {selected}.")
    if new.app:
        parts += (
            describe_app(new.app) if whole else ["(The files of the app as they were then are left out.)"]
        )
    if skill:
        parts += [f'<skill name="{skill["name"]}">', skill["steps"], "</skill>"]
        parts.append("The person chose this skill for the question. Follow it.")
    return "\n".join([*parts, "", new.question]).replace("\x00", "")


def text_of(message: dict) -> str:
    content = message["content"]
    if isinstance(content, str):
        return content
    return "\n".join(part["text"] for part in content if part["type"] == "text")


def words_of(earlier: list[dict]) -> list[str]:
    """What this chat was about: what the person asked, and the last answer, because "yes" can be the
    reply to it. Not the notebook that was open, which says nothing about the question."""
    words = [row["question"] for row in earlier]
    last = earlier[-1]["messages"] if earlier else []
    return words + [text_of(message) for message in last if message["role"] == "assistant"]


def without_steps(messages: list[dict]) -> list[dict]:
    """One earlier question: what was asked and what was said, without what happened in between."""
    if not messages:
        return []
    said = [text for message in messages[1:] if message["role"] == "assistant" and (text := text_of(message))]
    return [messages[0], {"role": "assistant", "content": "\n\n".join(said) or "(Done, without a text.)"}]


def without_mistakes(messages: list[dict]) -> list[dict]:
    """Leaves out the calls that didn't work, when Shifu went on after them. They led to nothing, and a
    small model repeats them."""
    wrong = {
        part["tool_use_id"]
        for message in messages
        if isinstance(message["content"], list)
        for part in message["content"]
        if part["type"] == "tool_result" and part.get("is_error")
    }
    kept = []
    for message in messages:
        content = message["content"]
        if isinstance(content, list):
            content = [part for part in content if (part.get("id") or part.get("tool_use_id")) not in wrong]
            if not content:
                continue
        if kept and kept[-1]["role"] == message["role"] == "assistant":
            # What stood between these two is gone. Most services want people and models in turns.
            kept[-1] = {"role": "assistant", "content": _parts(kept[-1]) + _parts(message)}
        else:
            kept.append({**message, "content": content})
    return kept


def _parts(message: dict) -> list[dict]:
    content = message["content"]
    return [{"type": "text", "text": content}] if isinstance(content, str) else content


def with_files(new: NewQuestion, text: str) -> dict:
    files = [{"type": "file", "id": str(file)} for file in dict.fromkeys(new.files)]
    return {"role": "user", "content": [*files, {"type": "text", "text": text}] if files else text}


def without_files(question: dict) -> dict:
    if isinstance(question["content"], str):
        return question
    text = next(part["text"] for part in question["content"] if part["type"] == "text")
    return {"role": "user", "content": f"(A file that came with this can't be read.)\n{text}"}


def describe_notebook(notebook: AskedNotebook) -> list[str]:
    seen = within_limit(notebook)
    parts = ["<notebook>"]
    for number, cell in enumerate(notebook.cells, 1):
        name = f' result_name="{cell.name}"' if cell.type == "sql" and cell.name else ""
        if cell.chart:
            used = {
                key: ", ".join(value) if isinstance(value, list) else value
                for key, value in cell.chart.model_dump(exclude={"type", "labels"}).items()
                if value
            }
            name += f' chart="{cell.chart.type}"' + "".join(f' {k}="{v}"' for k, v in used.items())
            name += ' labels="true"' if cell.chart.labels else ""
        source = cell.source if cell.id in seen else "(Left out, because the notebook is very long.)"
        parts += [f'<cell number="{number}" type="{cell.type}"{name}>', source]
        if cell.error:
            parts += ["<error>", cell.error, "</error>"]
        if cell.result:
            parts.append(f"<result>{cell.result}</result>")
        parts.append("</cell>")
    return [*parts, "</notebook>"]


def for_claude(result: dict, share_values: bool) -> tuple[str, bool]:
    if result["status"] == "stopped":
        return "Stopped by the person.", False
    if result["status"] == "failed":
        if result["error_quotes_data"] and not share_values:
            return HIDDEN, False
        return result["error"], False
    columns = ", ".join(f"{c['name']} ({c['type']})" for c in result["columns"])
    count = f"more than {len(result['rows']):,}" if result["more"] else f"{result['row_count']:,}"
    about = f"The query ran and the person sees the result. Rows: {count}. Columns: {columns}."
    if not share_values:
        return f"{about} The values are hidden from you.", True
    rows = [
        [cell[:SHARED_CELL] + "…" if cell and len(cell) > SHARED_CELL else cell for cell in row]
        for row in result["rows"][:SHARED_ROWS]
    ]
    lines = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    return f"{about}\nThe first {len(rows)} rows:\n{lines}", True


def without_nulls(value):
    """Postgres can't store this character in JSON."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [without_nulls(part) for part in value]
    if isinstance(value, dict):
        return {key: without_nulls(part) for key, part in value.items()}
    return value


def get_answers(request: Request) -> Answers:
    return request.app.state.answers


Runs = Annotated[Answers, Depends(get_answers)]


@router.get("/chats")
def list_chats(user: User, db: Db):
    return db.execute(
        """SELECT id, title, updated_at FROM chats WHERE user_id = %s AND workspace_id = %s
           ORDER BY updated_at DESC LIMIT 100""",
        mine(user),
    ).fetchall()


@router.get("/chats/{chat_id}")
def show_chat(chat_id: int, user: User, db: Db, runs: Runs):
    chat = find_chat(db, user, chat_id)
    questions = db.execute(
        """SELECT id, question, code, skill, status, events,
               coalesce((SELECT json_agg(json_build_object('id', f.id, 'name', name, 'media_type', media_type)
                   ORDER BY added_at) FROM chat_files f WHERE question_id = q.id), '[]') AS files,
               (SELECT json_build_object('good', good, 'note', note, 'shared', shared) FROM shifu_ratings
                WHERE question_id = q.id) AS rating
           FROM questions q WHERE chat_id = %s ORDER BY id""",
        [chat_id],
    ).fetchall()
    run = next((run for run in runs.active(user["id"]) if run.chat == chat_id), None)
    return {**chat, "questions": questions, "running": run.id if run else None}


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: int, user: User, db: Db, runs: Runs):
    find_chat(db, user, chat_id)
    for run in runs.active(user["id"]):
        if run.chat == chat_id:
            runs.stop(run)
    db.execute("DELETE FROM chats WHERE id = %s", [chat_id])


@router.post("/questions", status_code=202)
def ask(new: NewQuestion, user: SignedIn, runs: Runs):
    run = runs.ask(user, new)
    return {"chat_id": run.chat, "question_id": run.question, "run_id": run.id, "about": run.about}


@router.get("/questions/{question_id}")
def is_running(question_id: int, user: User, runs: Runs):
    """Lets every page show that Shifu is still answering, or that the answer is ready."""
    return {"running": any(run.question == question_id for run in runs.active(user["id"]))}


@router.get("/runs/{run_id}")
async def follow(run_id: uuid.UUID, user: SignedIn, runs: Runs):
    return stream(runs.find(run_id, user["id"]))


@router.post("/runs/{run_id}/stop", status_code=204)
def stop(run_id: uuid.UUID, user: SignedIn, runs: Runs):
    runs.stop(runs.find(run_id, user["id"]))
