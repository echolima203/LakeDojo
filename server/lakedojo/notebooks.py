"""Running the cells of a notebook.

A cell runs in the background, so it goes on when the browser closes. Each person has
their own Python, Rust and their own results, also in a shared notebook.
"""

import logging
import threading
import time
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import packages
from .ai_query import ANY
from .api import Db, SignedIn, User
from .live import LiveRun, LiveRuns, settled, stream
from .notebook_cells import CellId, PythonName, Source
from .python_cells import PythonUnavailable
from .workspace import find_item, run_and_record

router = APIRouter(prefix="/api/notebooks")

# How many rows of a SQL result Python gets.
PYTHON_ROWS = 1_000_000

log = logging.getLogger("lakedojo")


class NewCellRun(BaseModel):
    type: Literal["sql", "python", "rust"]
    source: Source
    name: PythonName = ""
    for_rust: bool = False
    """The notebook has Rust cells, which should be able to read this SQL result."""
    agreed: Annotated[int, Field(ge=0)] = 0
    """To how many questions to AI models the person said yes."""


class CellRun(LiveRun):
    def __init__(
        self,
        user: dict,
        notebook: int,
        cell: str,
        new: NewCellRun,
        for_job: bool = False,
        minutes: float | None = None,
    ) -> None:
        super().__init__(user)
        self.minutes = minutes
        self.notebook, self.cell, self.new, self.for_job = notebook, cell, new, for_job
        self.phase = new.type


class CellRuns(LiveRuns[CellRun]):
    def __init__(self, state) -> None:
        super().__init__()
        self.state = state

    def current(self, user_id: int, notebook: int) -> CellRun | None:
        return next((run for run in self.active(user_id) if run.notebook == notebook), None)

    def start(self, user: dict, notebook: int, cell: str, new: NewCellRun) -> CellRun:
        run = CellRun(user, notebook, cell, new)
        self.launch(
            run,
            self._work,
            lambda other: other.notebook == notebook,
            "Another cell is still running. Wait for it or stop it.",
        )
        return run

    def stop(self, run: CellRun) -> None:
        run.stop_asked = True
        if run.phase == "sql":
            self.state.runner.stop(run.id, run.user["id"])
        elif run.phase in ("python", "rust"):
            self.state.python.interrupt(run.user["id"], run.notebook, run.phase)

    def _work(self, run: CellRun) -> None:
        status, seconds = self.execute(run)
        try:
            self._save(run, status, seconds)
        except Exception:
            log.exception("Could not save the results of a notebook cell")
        run.end(status, seconds)

    def execute(self, run: CellRun) -> tuple[str, float]:
        """Runs the cell here and now, and says how it ended and how long it took."""
        started, status = time.monotonic(), "failed"
        try:
            status = self._sql(run) if run.new.type == "sql" else self._code(run)
        except PythonUnavailable as problem:
            run.events.append({"type": "error", "text": str(problem)})
        except Exception:
            log.exception("A notebook cell failed")
            run.events.append({"type": "error", "text": "Something went wrong on the server."})
        return status, time.monotonic() - started

    def _sql(self, run: CellRun) -> str:
        user, new = run.user, run.new
        keep = PYTHON_ROWS + 1 if new.name else 0
        result = run_and_record(
            self.state,
            user,
            run.id,
            new.source,
            keep=keep,
            for_job=run.for_job,
            minutes=run.minutes,
            agreed=ANY if run.for_job else new.agreed,
            source="job" if run.for_job else "notebook",
        )
        data = result.pop("data", None)
        if result["status"] != "done":
            if result["needs_yes"]:
                run.events.append(
                    {"type": "agree", "text": result["error"], "questions": result["needs_yes"]}
                )
            elif result["error"]:
                run.events.append({"type": "error", "text": result["error"]})
            if result["note"]:
                run.events.append({"type": "note", "text": result["note"]})
            return result["status"]
        run.events.append(
            {
                "type": "sql",
                **{k: result[k] for k in ("kind", "columns", "rows", "row_count", "more")},
                **{k: result[k] for k in ("nothing",) if result.get(k)},
            }
        )
        if result["note"]:
            run.events.append({"type": "note", "text": result["note"]})
        if data is None or run.stop_asked:
            return "done"
        if data.num_rows > PYTHON_ROWS:
            data = data.slice(0, PYTHON_ROWS)
            run.events.append({"type": "note", "text": f"{new.name} holds the first {PYTHON_ROWS:,} rows."})
        run.phase = "python"
        put = self.state.python.put(user["id"], run.notebook, new.name, data, new.for_rust)
        return self._follow(run, put)

    def _code(self, run: CellRun) -> str:
        new, source, place = run.new, run.new.source, (run.user["id"], run.notebook)
        if new.type == "python":
            lines, source = packages.split(source)
            for line in lines:
                run.phase = "packages"
                try:
                    status = self._follow(
                        run, packages.install(self.state, *place, line, lambda: run.stop_asked)
                    )
                except packages.PackageError as problem:
                    run.events.append({"type": "error", "text": str(problem)})
                    status = "failed"
                except packages.Stopped:
                    status = "stopped"
                if status != "done" or run.stop_asked:
                    return "stopped" if run.stop_asked else status
            run.phase = "python"
        self.state.web_door.take_blocked(*place)  # of code that was still running in the background
        self.state.ai.start_cell(run.user, run.notebook, run.for_job)
        status = "failed"
        try:
            status = self._follow(run, self.state.python.run(*place, source, new.type))
        finally:
            if note := self.state.ai.end_cell(*place, status == "done"):
                run.events.append({"type": "note", "text": note})
        if blocked := self.state.web_door.take_blocked(*place):
            run.events.append(blocked)
        return status

    def _follow(self, run: CellRun, events) -> str:
        for event in events:
            if event["type"] == "end":
                if event.get("restarted"):
                    name = run.phase.capitalize()
                    text = f"{name} had to be restarted to stop this. Run the cells again from the top."
                    run.events.append({"type": "note", "text": text})
                return event["status"]
            run.events.append(event)
        return "failed"

    def _save(self, run: CellRun, status: str, seconds: float) -> None:
        with self.state.pool.connection() as db:
            db.execute(
                """INSERT INTO cell_results (item_id, user_id, cell_id, status, seconds, outputs)
                   SELECT id, %s, %s, %s, %s, %s FROM items WHERE id = %s
                   ON CONFLICT (item_id, user_id, cell_id) DO UPDATE SET status = excluded.status,
                       seconds = excluded.seconds, outputs = excluded.outputs, finished_at = now()""",
                [run.user["id"], run.cell, status, seconds, Jsonb(settled(run.events)), run.notebook],
            )


def cell_runs(request: Request) -> CellRuns:
    return request.app.state.cell_runs


Runs = Annotated[CellRuns, Depends(cell_runs)]


@router.get("/{item_id}/results")
def show_results(item_id: int, user: User, db: Db, runs: Runs):
    find_item(db, user, item_id, "read", kind="notebook")
    rows = db.execute(
        """SELECT cell_id, status, seconds, outputs FROM cell_results
           WHERE item_id = %s AND user_id = %s""",
        [item_id, user["id"]],
    ).fetchall()
    run = runs.current(user["id"], item_id)
    return {
        "cells": {row.pop("cell_id"): row for row in rows},
        "running": {"id": run.id, "cell": run.cell} if run else None,
    }


@router.post("/{item_id}/cells/{cell_id}/run", status_code=202)
def run_cell(item_id: int, cell_id: CellId, new: NewCellRun, user: User, db: Db, runs: Runs):
    find_item(db, user, item_id, "read", kind="notebook")
    return {"id": runs.start(user, item_id, cell_id, new).id}


@router.get("/runs/{run_id}")
async def follow_run(run_id: uuid.UUID, user: SignedIn, runs: Runs):
    """One line of JSON per event, from the start of the run until its end."""
    run = runs.find(run_id, user["id"])
    return stream(run)


@router.post("/runs/{run_id}/stop", status_code=204)
def stop_run(run_id: uuid.UUID, user: SignedIn, runs: Runs):
    run = runs.find(run_id, user["id"])
    # Stopping can take a few seconds. The page sees the end of the run anyway.
    threading.Thread(target=runs.stop, args=[run], daemon=True).start()


@router.post("/{item_id}/restart", status_code=204)
def restart(item_id: int, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        find_item(db, user, item_id, "read", kind="notebook")
    try:
        state.python.stop(user["id"], item_id)
    except PythonUnavailable as problem:
        raise HTTPException(503, str(problem)) from None
