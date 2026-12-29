"""ai_query: questions to AI models from SQL and from Python in a notebook.

The keys stay here. DuckDB calls `lakedojo_ask` in this process, and Python in a notebook sends its
questions through the same socket as its calls to the web. A column can hold many questions, and each
one costs money. So the questions are counted before the first one leaves, and above a limit the person
has to agree. Within one query or cell, the same question goes out only once.
"""

import hashlib
import json
import logging
import select
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass

import httpx2
import pyarrow

from .ai_ask import AiModel, ask, ask_claude, explain
from .ai_models import open_models, read_limits
from .claude import ShifuError
from .costs import Used
from .lake import LakeError
from .other_models import Failed

log = logging.getLogger("lakedojo")

AT_ONCE = 8
"""How many questions of one query or cell are with the model at the same time."""
MAX_QUESTION = 400_000
WAITS = (5, 15, 30, 60, 60, 60)
"""Seconds before asking again, when a service is busy or has a limit for each minute."""
KEEP_SECONDS = 3600
MAX_BODY = 50 * 1024 * 1024
ANY = 10**9
"""For a job, where nobody can agree. The admin's limit still counts."""

NOT_HERE = (
    "ai_query doesn't work here, because the same questions would go to the model again and again. Save "
    "the answers in a table first, with a query, a notebook or a job. Then use that table."
)

Key = tuple[int, str, str]


class NeedsYes(LakeError):
    """The person has to agree first."""

    def __init__(self, message: str, questions: int) -> None:
        super().__init__(message)
        self.questions = questions


class Halted(Exception):
    """The person stopped it."""


@dataclass
class Kept:
    """Answers that were paid for, of a query that failed or was stopped before its end."""

    at: float
    answers: dict[Key, str | None]


class Desk:
    """Knows which questions are going on."""

    def __init__(self, state) -> None:
        self.state = state
        self.kept: dict[int, Kept] = {}
        self.cells: dict[tuple[int, int], Asking] = {}
        self.lock = threading.Lock()

    def open(self, user: dict, agreed: int, stopped: Callable[[], bool]) -> "Asking":
        with self.state.pool.connection() as db:
            models, limits = open_models(db, self.state.vault), read_limits(db)
        with self.lock:
            now = time.monotonic()
            self.kept = {one: kept for one, kept in self.kept.items() if now - kept.at < KEEP_SECONDS}
            kept = self.kept.get(user["id"])
        return Asking(self, user, models, limits, agreed, stopped, dict(kept.answers) if kept else {})

    def keep(self, user_id: int, answers: dict[Key, str | None]) -> None:
        with self.lock:
            if answers:
                self.kept[user_id] = Kept(time.monotonic(), answers)
            else:
                self.kept.pop(user_id, None)

    # Python in a notebook

    def start_cell(self, user: dict, notebook: int, for_job: bool) -> None:
        self.end_cell(user["id"], notebook, True)  # of code that was still running in the background
        asking = self.open(user, ANY if for_job else 0, lambda: False)
        with self.lock:
            self.cells[user["id"], notebook] = asking

    def end_cell(self, user_id: int, notebook: int, worked: bool) -> str | None:
        with self.lock:
            asking = self.cells.pop((user_id, notebook), None)
        if not asking:
            return None
        asking.close(worked)
        return asking.summary()

    def from_python(self, asked: socket.socket, user_id: int, notebook: int, headers: list[str], body: bytes):
        """One call of ai_query in Python. Everything, also a problem, goes back as JSON."""
        try:
            size = next(
                int(value)
                for name, _, value in (line.partition(":") for line in headers)
                if name.strip().lower() == "content-length"
            )
            if size > MAX_BODY:
                raise LakeError("This is too much text for one call. Ask in smaller parts.")
            while len(body) < size:
                part = asked.recv(65536)
                if not part:
                    raise ConnectionError
                body += part
            given = json.loads(body)
            model, prompts, agreed = str(given["model"]), list(given["prompts"]), int(given["at_most"] or 0)
            with self.lock:
                asking = self.cells.get((user_id, notebook))
            if not asking:
                raise LakeError("ai_query only works while a cell is running.")
            asking.stopped = lambda: _is_closed(asked)
            answers = asking.ask_all(model, [None if one is None else str(one) for one in prompts], agreed)
            reply = {"answers": answers}
        except NeedsYes as problem:
            reply = {"error": f"{problem} If that is right, add at_most={problem.questions} to ai_query."}
        except (LakeError, ValueError, KeyError, TypeError, StopIteration) as problem:
            text = str(problem) if isinstance(problem, LakeError) else "LakeDojo can't read this call."
            reply = {"error": text}
        except Halted:
            return
        data = json.dumps(reply).encode()
        head = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
        asked.sendall(f"{head}Connection: close\r\n\r\n".encode() + data)


def _is_closed(asked: socket.socket) -> bool:
    try:
        return bool(select.select([asked], [], [], 0)[0]) and not asked.recv(1, socket.MSG_PEEK)
    except OSError:
        return True


class Asking:
    """The questions of one query or one cell."""

    def __init__(self, desk, user, models, limits, agreed, stopped, answers) -> None:
        self.desk, self.user = desk, user
        self.models: dict[str, AiModel] = models
        self.limits, self.agreed, self.stopped = limits, agreed, stopped
        self.id = uuid.uuid4().hex
        self.answers: dict[Key, str | None] = answers
        self.waiting: dict[Key, Future] = {}
        self.problem: LakeError | None = None
        self.counting = False
        self.seen: dict[str, tuple[str, int]] = {}
        """While counting: for each question a short name, with its model and length."""
        self.used: list[Used] = []
        self.sent, self.declined = 0, 0
        self.closed = False
        self.pause_until = 0.0
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(AT_ONCE, thread_name_prefix="ai-query")

    # SQL

    def __enter__(self) -> "Asking":
        _open[self.id] = self
        return self

    def __exit__(self, kind, *_) -> None:
        _open.pop(self.id, None)
        self.close(kind is None)

    def count(self, read: Callable[[], None]) -> None:
        """`read` runs the query, where every question gets an empty answer. Nothing is sent."""
        self.counting = True
        try:
            read()
        finally:
            self.counting = False
        self._agree(list(self.seen.values()))

    def fill(self, names: Iterable[str | None], prompts: Iterable[str | None]) -> list[str | None]:
        """A part of a column. DuckDB can ask for the same part more than once, and from several threads."""
        if self.problem:
            raise self.problem
        keys = [
            None if name is None or prompt is None else self._key(name, prompt)
            for name, prompt in zip(names, prompts, strict=True)
        ]
        if self.counting:
            return self._note(keys)
        return self._answer(keys)

    def _note(self, keys: list[Key | None]) -> list[str | None]:
        with self.lock:
            for key in keys:
                if key and key not in self.answers:
                    short = hashlib.sha256(json.dumps(key).encode()).hexdigest()
                    self.seen[short] = (self._name(key), len(key[2]))
            if len(self.seen) > self.limits["at_most"]:
                raise self._failed(self._too_many())
        return [None if key is None else self.answers.get(key, "") for key in keys]

    # Python

    def ask_all(self, name: str, prompts: list[str | None], agreed: int) -> list[str | None]:
        """All the questions are here, so they can be counted without another look."""
        self.agreed, self.problem = max(self.agreed, agreed), None
        keys = [None if prompt is None else self._key(name, prompt) for prompt in prompts]
        with self.lock:
            new = {key for key in keys if key and key not in self.answers and key not in self.waiting}
        self._agree([(name, len(key[2])) for key in new])
        return self._answer(keys)

    # Both

    def _key(self, name: str, prompt: str) -> Key:
        model = self.models.get(name)
        if not model:
            names = ", ".join(sorted(self.models))
            raise self._failed(
                f"There is no AI model called {name[:100]}. You can use: {names}."
                if names
                else "There are no AI models yet. An admin can add one on the page “AI models”."
            )
        if len(prompt) > MAX_QUESTION:
            raise self._failed(f"One question has {len(prompt):,} characters. That is too long for a model.")
        return model.id, model.model, prompt

    def _name(self, key: Key) -> str:
        return next(name for name, model in self.models.items() if model.id == key[0])

    def _failed(self, text: str) -> LakeError:
        """Remembered too, because DuckDB only passes on the text of an error in its own words."""
        self.problem = self.problem or LakeError(text)
        return self.problem

    @property
    def limit(self) -> int:
        return min(self.limits["at_most"], max(self.limits["ask_above"], self.agreed))

    def _too_many(self) -> str:
        return (
            f"This needs more than {self.limits['at_most']:,} questions to AI models, the most that an admin "
            "allows at a time. Use fewer rows, or change the limit on the page “AI models”."
        )

    def _agree(self, new: list[tuple[str, int]]) -> None:
        """Whether these questions can go out, each with its model and length."""
        total = self.sent + len(new)
        if total <= self.limit:
            return
        if total > self.limits["at_most"]:
            raise LakeError(self._too_many())
        models = {name: self.models[name] for name, _ in new}
        to = " and ".join(f"{name} ({model.sent_to})" for name, model in sorted(models.items()))
        tokens = max(1, sum(length for _, length in new) // 4)
        price = sum(models[name].price * length / 4 for name, length in new)
        cost = f", at least ${max(price, 0.01):,.2f}" if price else ""
        raise NeedsYes(
            f"This sends {len(new):,} questions to {to}: about {tokens:,} tokens to read{cost}, "
            "and the answers come on top.",
            total,
        )

    def _answer(self, keys: list[Key | None]) -> list[str | None]:
        with self.lock:
            for key in keys:
                if key is None or key in self.answers or key in self.waiting:
                    continue
                if self.sent >= self.limit:
                    raise self._failed(
                        f"This needs more questions than the {self.limit:,} that were counted. That happens "
                        "when one question uses the answer of another. Save the first answers in a table."
                    )
                if self.closed:
                    raise Halted
                self.sent += 1
                self.waiting[key] = self.pool.submit(self._ask, key)
            waiting = [self.waiting[key] for key in keys if key in self.waiting]
        left = set(waiting)
        while left:
            if self.problem:
                raise self.problem
            if self.stopped():
                raise Halted
            left = wait(left, timeout=0.1).not_done
        for one in waiting:
            try:
                one.result()
            except CancelledError:
                raise Halted from None
        return [None if key is None else self.answers[key] for key in keys]

    def _ask(self, key: Key) -> None:
        model = self.models[self._name(key)]
        try:
            text, used = self._patiently(model, key[2])
        except Halted:
            raise
        except ShifuError as problem:
            raise self._failed(f"{self._name(key)}: {problem}") from None
        except Exception:
            log.exception("A question to an AI model failed")
            raise self._failed("Something went wrong on the server.") from None
        else:
            with self.lock:
                self.answers[key] = text
                self.used += used
                self.declined += text is None
        finally:
            with self.lock:
                self.waiting.pop(key, None)

    def _patiently(self, model: AiModel, prompt: str) -> tuple[str | None, list[Used]]:
        for seconds in (*WAITS, None):
            while (left := self.pause_until - time.monotonic()) > 0:
                self._go_on()
                time.sleep(min(left, 0.2))
            self._go_on()
            try:
                text, used = ask_claude(model, prompt) if model.service == "claude" else ask(model, prompt)
            except Failed as error:
                if seconds is None or error.status not in (202, 429, 500, 502, 503, 504, 529):
                    raise ShifuError(explain(model, error)) from None
                # The others wait too, because the limit counts for all of them.
                self.pause_until = time.monotonic() + max(seconds, min(error.wait or 0, 120))
                continue
            except httpx2.HTTPError as error:
                raise ShifuError(explain(model, error)) from None
            self._write_down(used)
            return text, used
        raise AssertionError

    def _go_on(self) -> None:
        if self.closed or self.problem or self.stopped():
            raise Halted

    def _write_down(self, usage: list[Used]) -> None:
        """At once, so that nothing gets lost when the query is stopped."""
        with self.desk.state.pool.connection() as db:
            for used in usage:
                db.execute(
                    """INSERT INTO ai_usage (user_id, workspace_id, model, input_tokens, cache_read_tokens,
                                             cache_write_tokens, output_tokens, cost)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    [
                        self.user["id"],
                        self.user["workspace"],
                        used.model,
                        used.input,
                        used.cache_read,
                        used.cache_write,
                        used.output,
                    ]
                    + [used.cost],
                )

    def close(self, worked: bool) -> None:
        self.closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
        # What is with the model now still comes in there.
        self.desk.keep(self.user["id"], {} if worked else self.answers)

    def summary(self) -> str | None:
        """For under the result."""
        with self.lock:
            used, declined, sent = list(self.used), self.declined, self.sent
        if not sent:
            return None
        tokens = sum(one.input + one.cache_read + one.cache_write + one.output for one in used)
        costs = [one.cost for one in used]
        text = f"{sent:,} {'question' if sent == 1 else 'questions'} to AI models, {tokens:,} tokens"
        if costs and None not in costs:
            total = sum(costs)
            text += f", about ${total:,.2f}" if total >= 0.01 else ", less than $0.01"
        if declined:
            text += f". The model declined {declined:,}, and left {'it' if declined == 1 else 'them'} empty"
        return text + "."


# In DuckDB

_open: dict[str, Asking] = {}


def add_to(con) -> None:
    """Gives the engine for people's SQL the function behind ai_query. The first text says who asks."""
    con.create_function(
        "lakedojo_ask", _ask_from_sql, ["VARCHAR"] * 3, "VARCHAR", type="arrow", null_handling="special"
    )


def _ask_from_sql(ids, names, prompts):
    asking = _open.get(ids[0].as_py())
    if not asking:
        raise Halted
    return pyarrow.array(asking.fill(names.to_pylist(), prompts.to_pylist()), pyarrow.string())


def macro(asking: Asking | None) -> str:
    """Without `asking`, one that only has the right type."""
    inside = f"lakedojo_ask('{asking.id}', model::VARCHAR, prompt::VARCHAR)" if asking else "NULL::VARCHAR"
    return f"CREATE OR REPLACE TEMP MACRO ai_query(model, prompt) AS {inside}"
