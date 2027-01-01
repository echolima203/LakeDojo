"""Jobs: saved queries and notebooks that run one after another, on a schedule. A step can also send a
table to another database.

A job runs with the rights that its owner has at that moment. Only its owner sees it.

Someone else who may change a notebook could use this to run their own code with the rights of
the owner of the job. So when another person changed a step, the job stops before it, until the
owner of the job has saved the job again.

A job that runs from Git takes what is in the branch at that moment. Its owner chose that, and with
it everyone who may push to that branch.
"""

import contextlib
import logging
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from . import sending
from .ai_query import ANY
from .api import Db, User, mine, person_in
from .catalog import Editor
from .git_folders import fetch, for_job, remote_of, to_content
from .git_remote import Snapshot
from .lake import LakeError
from .live import settled
from .notebook_cells import Notebook
from .notebooks import CellRun, NewCellRun
from .notices import Notify
from .python_cells import PythonUnavailable
from .runner import Stopped, TooBusy
from .schedule import Schedule, Zone, next_run
from .sending import Send
from .workspace import Title, find_item, run_and_record

router = APIRouter(prefix="/api/jobs")

MAX_JOBS_AT_ONCE = 3
# Older runs keep their status, but not what they showed.
KEEP_OUTPUTS = 20
KEEP_RUNS = 200
NOT_IN_GIT = "{} is not in one of your Git folders, or was not committed yet."
RESTARTED = "LakeDojo was restarted during this run."

log = logging.getLogger("lakedojo")


class NewJob(BaseModel):
    name: Title
    steps: Annotated[list[int | Send], Field(min_length=1, max_length=50)]
    """The ids of queries and notebooks, and what to send, in the order in which they run."""
    schedule: Schedule | None
    zone: Zone
    paused: bool = False
    notify: Notify = Notify()
    from_git: bool = False
    """Runs the steps as they are in Git then, and not as they are in LakeDojo."""


class StepFailed(Exception):
    pass


class _JobRun:
    def __init__(self, run_id: uuid.UUID, job: dict, owner: dict, steps: list[dict]) -> None:
        self.id, self.job, self.owner, self.steps = run_id, job, owner, steps
        self.stop_asked = False
        self.launched = time.monotonic()
        self.cell: CellRun | None = None
        self.query: uuid.UUID | None = None
        self.snapshots: dict[int, Snapshot] = {}
        """The newest files of the Git folders that this run uses."""


class Jobs:
    """Starts the jobs that are due, and runs them."""

    def __init__(self, state) -> None:
        self.state = state
        self.seconds = float(os.environ.get("LAKEDOJO_JOBS_CHECK_SECONDS", "10"))
        self._runs: dict[uuid.UUID, _JobRun] = {}
        self._places = threading.Semaphore(MAX_JOBS_AT_ONCE)
        self._closed = threading.Event()

    def open(self) -> None:
        with self.state.pool.connection() as db:
            db.execute(
                """UPDATE job_run_steps s SET status = CASE s.status WHEN 'running' THEN 'failed'
                       ELSE 'skipped' END
                   FROM job_runs r WHERE r.id = run_id AND r.status IN ('waiting', 'running')
                       AND s.status IN ('waiting', 'running')"""
            )
            broken = db.execute(
                """UPDATE job_runs r SET status = 'failed', error = %s FROM jobs j
                   WHERE j.id = job_id AND r.status IN ('waiting', 'running')
                   RETURNING r.id AS run, j.id, j.name, owner_id, j.workspace_id, notify""",
                [RESTARTED],
            ).fetchall()
        for job in broken:
            self._tell(job, job["run"], "failed", RESTARTED)
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self) -> None:
        self._closed.set()

    def _watch(self) -> None:
        while not self._closed.wait(self.seconds):
            try:
                while self._start_one_that_is_due():
                    pass
            except Exception:
                log.exception("Could not start the jobs that are due")

    def _start_one_that_is_due(self) -> bool:
        with self.state.pool.connection() as db:
            job = db.execute(
                """SELECT j.id, j.name, owner_id, j.workspace_id, schedule, zone, notify, from_git
                   FROM jobs j JOIN users u ON u.id = owner_id
                   WHERE next_run_at <= now() AND NOT paused AND u.active
                   ORDER BY next_run_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED"""
            ).fetchone()
            if not job:
                return False
            # After a time without LakeDojo, a job that was missed runs once, and not once for each time.
            schedule = TypeAdapter(Schedule).validate_python(job["schedule"])
            db.execute(
                "UPDATE jobs SET next_run_at = %s WHERE id = %s",
                [next_run(schedule, job["zone"], datetime.now(UTC)), job["id"]],
            )
            busy = db.execute(
                "SELECT FROM job_runs WHERE job_id = %s AND status IN ('waiting', 'running')", [job["id"]]
            ).fetchone()
            if busy is not None:
                db.execute(
                    """INSERT INTO job_runs (id, job_id, scheduled, status, error) VALUES (%s, %s, true,
                       'skipped', 'The run before this one was still busy.')""",
                    [uuid.uuid4(), job["id"]],
                )
                return True
            run = self._prepare(db, job, scheduled=True)
        self._launch(run)
        return True

    def start(self, db: psycopg.Connection, job: dict) -> uuid.UUID:
        try:
            run = self._prepare(db, job, scheduled=False)
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, "This job is already running.") from None
        db.commit()  # the work needs to see it
        self._launch(run)
        return run.id

    def _prepare(self, db: psycopg.Connection, job: dict, scheduled: bool) -> _JobRun:
        run_id = uuid.uuid4()
        db.execute(
            "INSERT INTO job_runs (id, job_id, scheduled, status) VALUES (%s, %s, %s, 'waiting')",
            [run_id, job["id"], scheduled],
        )
        db.execute(
            """INSERT INTO job_run_steps (run_id, position, kind, name, status)
               SELECT %s, position,
                   CASE WHEN s.send IS NOT NULL THEN 'send' ELSE coalesce(i.kind, 'query') END,
                   coalesce(i.name, s.name), 'waiting'
               FROM job_steps s LEFT JOIN items i ON i.id = item_id AND i.deleted_at IS NULL
               WHERE job_id = %s""",
            [run_id, job["id"]],
        )
        steps = db.execute(
            """SELECT position, i.id AS item_id, s.name, s.version, s.send, s.connection_id
               FROM job_steps s LEFT JOIN items i ON i.id = item_id AND i.deleted_at IS NULL
               WHERE job_id = %s ORDER BY position""",
            [job["id"]],
        ).fetchall()
        # Nobody: the owner has left the workspace. Then the run says so, and does nothing.
        owner = person_in(db, job["owner_id"], job["workspace_id"])
        return _JobRun(run_id, job, owner, steps)

    def _launch(self, run: _JobRun) -> None:
        self._runs[run.id] = run
        threading.Thread(target=self._work, args=[run], daemon=True).start()

    def running(self) -> list[dict]:
        now = time.monotonic()
        return [
            {"id": run.id, "user": run.job["owner_id"], "seconds": now - run.launched}
            for run in list(self._runs.values())
        ]

    def stop(self, run_id: uuid.UUID) -> None:
        run = self._runs.get(run_id)
        if not run:
            return
        run.stop_asked = True
        # Again and again, because what runs may be between two steps or still starting.
        while run_id in self._runs and not self._closed.wait(0.5):
            if cell := run.cell:
                with contextlib.suppress(PythonUnavailable):
                    self.state.cell_runs.stop(cell)
            elif query := run.query:
                self.state.runner.stop(query, run.owner["id"])

    def _work(self, run: _JobRun) -> None:
        try:
            with self._places:
                self._run(run)
        except Exception:
            if self._closed.is_set():
                return  # LakeDojo stops. The next start marks this run as failed.
            log.exception("A job failed")
            self._end(run, "failed", "Something went wrong on the server.", None)
        finally:
            del self._runs[run.id]

    def _run(self, run: _JobRun) -> None:
        self._execute("UPDATE job_runs SET status = 'running' WHERE id = %s", [run.id])
        started, status, error = time.monotonic(), "done", None
        if not run.owner:
            return self._end(run, "failed", LEFT, 0)
        for step in run.steps:
            if run.stop_asked:
                status = "stopped"
                break
            status, error = self._step(run, step)
            if status != "done":
                break
        self._end(run, status, error and f"{step['name']}: {error}", time.monotonic() - started)

    def _end(self, run: _JobRun, status: str, error: str | None, seconds: float | None) -> None:
        with self.state.pool.connection() as db:
            db.execute(
                "UPDATE job_run_steps SET status = 'skipped' WHERE run_id = %s AND status = 'waiting'",
                [run.id],
            )
            db.execute(
                "UPDATE job_runs SET status = %s, error = %s, seconds = %s WHERE id = %s",
                [status, error, seconds, run.id],
            )
            older = "SELECT id FROM job_runs WHERE job_id = %s ORDER BY created_at DESC OFFSET %s"
            db.execute(
                f"UPDATE job_run_steps SET cells = '[]' WHERE cells <> '[]' AND run_id IN ({older})",
                [run.job["id"], KEEP_OUTPUTS],
            )
            db.execute(f"DELETE FROM job_runs WHERE id IN ({older})", [run.job["id"], KEEP_RUNS])
        self._tell(run.job, run.id, status, error)

    def _tell(self, job: dict, run_id: uuid.UUID, status: str, error: str | None) -> None:
        good = status == "done"
        if status != "failed" and not (good and job["notify"].get("good")):
            return
        title = f"Job {'done' if good else 'failed'}: {job['name']}"
        path = f"/jobs/{job['id']}/runs/{run_id}"
        self.state.notices.tell(
            job["owner_id"], job["notify"], title, "", path, error or "", good, job["workspace_id"]
        )

    def _step(self, run: _JobRun, step: dict) -> tuple[str, str | None]:
        where = [run.id, step["position"]]
        self._execute(
            "UPDATE job_run_steps SET status = 'running' WHERE run_id = %s AND position = %s", where
        )
        started, cells, status, error, sent = time.monotonic(), [], "failed", None, None
        try:
            if step["send"]:
                work, item = self._send, step
            else:
                item = self._item(run, step)
                work = self._notebook if item["kind"] == "notebook" else self._query
            for cell in work(run, item):
                sent = cell.pop("rows_sent", None)
                cells.append(cell)
                status = cell["status"]
                self._save_cells(cells, where)
            if not cells:
                raise StepFailed("There is nothing to run in it.")
            if status == "failed":
                errors = [output["text"] for output in cells[-1]["outputs"] if output["type"] == "error"]
                error = "\n".join(errors)[-2000:] or "It failed."
        except StepFailed as problem:
            status, error = "failed", str(problem)
        self._execute(
            """UPDATE job_run_steps SET status = %s, error = %s, seconds = %s, rows_sent = %s
               WHERE run_id = %s AND position = %s""",
            [status, error, time.monotonic() - started, sent, *where],
        )
        return status, error

    def _item(self, run: _JobRun, step: dict) -> dict:
        if step["item_id"] is None:
            raise StepFailed("It was deleted. Put it back from the trash, or change the steps of this job.")
        with self.state.pool.connection() as db:
            try:
                item = find_item(db, run.owner, step["item_id"], "read")
            except HTTPException:
                raise StepFailed("It isn't shared with you any more.") from None
            saved = db.execute(
                "SELECT content, updated_by FROM items WHERE id = %s", [step["item_id"]]
            ).fetchone()
        if run.job["from_git"]:
            return item | {"content": self._from_git(run, step)}
        if saved["updated_by"] != run.owner["id"] and item["version"] != step["version"]:
            raise StepFailed(
                f"{item['updated_by']} changed it, and it would run with your access. "
                "Look at the change, then edit this job and save it to agree."
            )
        return item | {"content": saved["content"]}

    def _from_git(self, run: _JobRun, step: dict) -> str:
        with self.state.pool.connection() as db:
            folder = for_job(db, run.owner, step["item_id"])
        if not folder:
            raise StepFailed(NOT_IN_GIT.format(step["name"]))
        if folder["folder_id"] not in run.snapshots:
            try:
                found = fetch(remote_of(self.state, folder), folder["branch"])
            except HTTPException as problem:
                raise StepFailed(f"Could not get the newest version from Git. {problem.detail}") from None
            run.snapshots[folder["folder_id"]] = found
            commits = ", ".join(f"{one.branch} {(one.head or '')[:7]}" for one in run.snapshots.values())
            self._execute("UPDATE job_runs SET git_commit = %s WHERE id = %s", [commits, run.id])
        snapshot, path = run.snapshots[folder["folder_id"]], folder["path"]
        if path not in snapshot.files:
            raise StepFailed(f"{path} is no longer in the branch {snapshot.branch} in Git.")
        content = to_content(path, snapshot.read(path))
        if content is None:
            raise StepFailed(f"LakeDojo can't read {path} as it is in Git now.")
        return content

    def _query(self, run: _JobRun, item: dict):
        run.query = uuid.uuid4()
        try:
            result = run_and_record(
                self.state,
                run.owner,
                run.query,
                item["content"],
                item["id"],
                for_job=True,
                minutes=self.state.runner.job_minutes,
                agreed=ANY,
                source="job",
            )
        finally:
            run.query = None
        if result["status"] == "done":
            shown = {key: result[key] for key in ("kind", "columns", "rows", "row_count", "more")}
            outputs = [{"type": "sql", **shown}]
        else:
            outputs = [{"type": "error", "text": result["error"]}] if result["error"] else []
        yield {
            "type": "sql",
            "source": item["content"],
            "status": result["status"],
            "seconds": result["seconds"],
            "outputs": outputs,
        }

    def _send(self, run: _JobRun, step: dict):
        run.query, started = uuid.uuid4(), time.monotonic()
        status, sent, outputs = "failed", None, []
        try:
            done = sending.run(self.state, run.owner, run.query, step)
            status, sent = "done", done["rows"]
            outputs = [{"type": "text", "text": sending.describe(step["send"], done)}]
        except Stopped:
            status = "stopped"
        except (LakeError, TooBusy, HTTPException) as problem:
            message = problem.detail if isinstance(problem, HTTPException) else str(problem)
            outputs = [{"type": "error", "text": message}]
        finally:
            run.query = None
        yield {
            "type": "send",
            "source": f"{step['name']}, {MODES[step['send']['mode']].format(', '.join(step['send']['key']))}",
            "status": status,
            "seconds": time.monotonic() - started,
            "outputs": outputs,
            "rows_sent": sent,
        }

    def _notebook(self, run: _JobRun, item: dict):
        cells = Notebook.model_validate_json(item["content"]).cells
        for_rust = any(cell.type == "rust" for cell in cells)
        # Apart from the owner's own variables in this notebook. The ids of real notebooks are above 0.
        place = -run.job["id"]
        try:
            for number, cell in enumerate(cells, 1):
                if cell.type == "text" or not cell.source.strip():
                    continue
                name = cell.name if cell.type == "sql" else ""
                try:
                    new = NewCellRun(type=cell.type, source=cell.source, name=name, for_rust=for_rust)
                except ValidationError:
                    raise StepFailed(f"The result of cell {number} has a name that can't be used.") from None
                run.cell = CellRun(
                    run.owner, place, cell.id, new, for_job=True, minutes=self.state.runner.job_minutes
                )
                if run.stop_asked:
                    status, seconds = "stopped", 0
                else:
                    status, seconds = self.state.cell_runs.execute(run.cell)
                yield {
                    "type": cell.type,
                    "source": cell.source,
                    "status": status,
                    "seconds": seconds,
                    "outputs": settled(run.cell.events),
                }
                if status != "done":
                    return
        finally:
            run.cell = None
            if any(cell.type != "text" for cell in cells):
                try:
                    self.state.python.stop(run.owner["id"], place)
                except PythonUnavailable:
                    pass

    def _execute(self, sql: str, values: list) -> None:
        with self.state.pool.connection() as db:
            db.execute(sql, values)

    def _save_cells(self, cells: list[dict], where: list) -> None:
        self._execute(
            "UPDATE job_run_steps SET cells = %s WHERE run_id = %s AND position = %s", [Jsonb(cells), *where]
        )


MODES = {"replace": "replace all rows", "update": "update and add rows by {}"}
LEFT = "The owner of this job is not in this workspace any more."
JOBS = """
    SELECT j.id, j.name, j.schedule, j.zone, j.paused, j.notify, j.from_git,
        CASE WHEN NOT j.paused THEN j.next_run_at END AS next_run_at,
        (SELECT json_agg(json_build_object(
                'item_id', i.id, 'name', coalesce(i.name, s.name),
                'kind', CASE WHEN s.send IS NOT NULL THEN 'send' ELSE i.kind END,
                'send', s.send || jsonb_build_object('connection', c.name)) ORDER BY position)
            FROM job_steps s LEFT JOIN items i ON i.id = item_id AND i.deleted_at IS NULL
                LEFT JOIN connections c ON c.id = connection_id
            WHERE job_id = j.id) AS steps,
        (SELECT row_to_json(r) FROM (SELECT id, status, error, created_at, seconds, scheduled FROM job_runs
            WHERE job_id = j.id ORDER BY created_at DESC LIMIT 1) r) AS last_run
    FROM jobs j WHERE owner_id = %s AND j.workspace_id = %s"""


def find_job(db: psycopg.Connection, user: dict, job_id: int, lock: str = "") -> dict:
    job = db.execute(
        f"SELECT * FROM jobs WHERE id = %s AND owner_id = %s AND workspace_id = %s {lock}",
        [job_id, *mine(user)],
    ).fetchone()
    if not job:
        raise HTTPException(404, "This job does not exist.")
    return job


def save_steps(
    db: psycopg.Connection, user: dict, job_id: int, steps: list[int | Send], from_git: bool = False
) -> None:
    db.execute("DELETE FROM job_steps WHERE job_id = %s", [job_id])
    for position, item_id in enumerate(steps):
        if isinstance(item_id, Send):
            send, connection = item_id, sending.check(db, user, item_id)
            saved = Jsonb(send.model_dump(exclude={"connection"}))
            db.execute(
                """INSERT INTO job_steps (job_id, position, name, version, send, connection_id)
                   VALUES (%s, %s, %s, 0, %s, %s)""",
                [job_id, position, send.name, saved, connection],
            )
            continue
        item = find_item(db, user, item_id, "read")
        if item["kind"] not in ("query", "notebook"):
            raise HTTPException(422, f"A job can run queries and notebooks, but not {item['name']}.")
        if from_git and not for_job(db, user, item_id):
            raise HTTPException(422, NOT_IN_GIT.format(item["name"]))
        db.execute(
            "INSERT INTO job_steps (job_id, position, item_id, name, version) VALUES (%s, %s, %s, %s, %s)",
            [job_id, position, item_id, item["name"], item["version"]],
        )


def settings(new: NewJob) -> list:
    notify = Jsonb(new.notify.model_dump())
    if not new.schedule:
        return [new.name, None, new.zone, new.paused, notify, new.from_git, None]
    schedule = Jsonb(new.schedule.model_dump(mode="json"))
    moment = next_run(new.schedule, new.zone, datetime.now(UTC))
    return [new.name, schedule, new.zone, new.paused, notify, new.from_git, moment]


@router.get("")
def list_jobs(user: User, db: Db):
    return db.execute(f"{JOBS} ORDER BY lower(j.name), j.id", mine(user)).fetchall()


@router.post("", status_code=201)
def create_job(new: NewJob, user: Editor, db: Db):
    job = db.execute(
        """INSERT INTO jobs (name, schedule, zone, paused, notify, from_git, next_run_at, owner_id,
               workspace_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        [*settings(new), *mine(user)],
    ).fetchone()
    save_steps(db, user, job["id"], new.steps, new.from_git)
    return show_job(job["id"], user, db)


@router.get("/{job_id}")
def show_job(job_id: int, user: User, db: Db):
    find_job(db, user, job_id)
    return db.execute(f"{JOBS} AND j.id = %s", [*mine(user), job_id]).fetchone()


@router.put("/{job_id}")
def change_job(job_id: int, new: NewJob, user: Editor, db: Db):
    find_job(db, user, job_id, "FOR UPDATE")
    db.execute(
        """UPDATE jobs SET name = %s, schedule = %s, zone = %s, paused = %s, notify = %s,
               from_git = %s, next_run_at = %s WHERE id = %s""",
        [*settings(new), job_id],
    )
    save_steps(db, user, job_id, new.steps, new.from_git)
    return show_job(job_id, user, db)


class Pause(BaseModel):
    paused: bool


@router.put("/{job_id}/paused", status_code=204)
def pause_job(job_id: int, pause: Pause, user: User, db: Db):
    job = find_job(db, user, job_id, "FOR UPDATE")
    moment = None
    if job["schedule"]:
        schedule = TypeAdapter(Schedule).validate_python(job["schedule"])
        moment = next_run(schedule, job["zone"], datetime.now(UTC))
    db.execute("UPDATE jobs SET paused = %s, next_run_at = %s WHERE id = %s", [pause.paused, moment, job_id])


@router.delete("/{job_id}", status_code=204)
def delete_job(job_id: int, user: User, db: Db, request: Request):
    find_job(db, user, job_id, "FOR UPDATE")
    active = db.execute(
        "SELECT id FROM job_runs WHERE job_id = %s AND status IN ('waiting', 'running')", [job_id]
    ).fetchall()
    db.execute("DELETE FROM jobs WHERE id = %s", [job_id])
    for run in active:
        threading.Thread(target=request.app.state.jobs.stop, args=[run["id"]], daemon=True).start()


@router.post("/{job_id}/runs", status_code=202)
def start_job(job_id: int, user: Editor, db: Db, request: Request):
    job = find_job(db, user, job_id)
    return {"id": request.app.state.jobs.start(db, job)}


@router.get("/{job_id}/runs")
def list_runs(job_id: int, user: User, db: Db):
    find_job(db, user, job_id)
    return db.execute(
        """SELECT id, scheduled, status, error, created_at, seconds, git_commit,
               (SELECT sum(rows_sent)::bigint FROM job_run_steps WHERE run_id = id) AS rows_sent
           FROM job_runs WHERE job_id = %s ORDER BY created_at DESC LIMIT 100""",
        [job_id],
    ).fetchall()


def find_run(db: psycopg.Connection, user: dict, job_id: int, run_id: uuid.UUID) -> dict:
    find_job(db, user, job_id)
    run = db.execute(
        """SELECT id, scheduled, status, error, created_at, seconds, git_commit FROM job_runs
           WHERE job_id = %s AND id = %s""",
        [job_id, run_id],
    ).fetchone()
    if not run:
        raise HTTPException(404, "This run does not exist any more.")
    return run


@router.get("/{job_id}/runs/{run_id}")
def show_run(job_id: int, run_id: uuid.UUID, user: User, db: Db):
    run = find_run(db, user, job_id, run_id)
    steps = db.execute(
        """SELECT position, kind, name, status, error, seconds, rows_sent, cells FROM job_run_steps
           WHERE run_id = %s ORDER BY position""",
        [run_id],
    ).fetchall()
    return run | {"steps": steps}


@router.post("/{job_id}/runs/{run_id}/stop", status_code=204)
def stop_run(job_id: int, run_id: uuid.UUID, user: User, db: Db, request: Request):
    find_run(db, user, job_id, run_id)
    # Stopping can take a few seconds. The page sees the end of the run anyway.
    threading.Thread(target=request.app.state.jobs.stop, args=[run_id], daemon=True).start()
