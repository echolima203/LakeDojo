"""Alerts: look at a number on a schedule, and tell someone when it crosses a limit.

An alert reads with the rights that its owner has at that moment. Only its owner sees it.
"""

import contextlib
import logging
import os
import threading
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints, TypeAdapter

from .api import Db, User, mine, person_in
from .catalog import Editor
from .lake import LakeError
from .notices import Notify
from .schedule import Schedule, Zone, next_run
from .statement import understand
from .workspace import Title, run_and_record

router = APIRouter(prefix="/api/alerts")

MAX_AT_ONCE = 3
KEEP_CHECKS = 100
SAYS = {"above": "above", "below": "below", "equal": "equal to", "different": "different from"}

log = logging.getLogger("lakedojo")

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200, pattern=r"^[^\x00]*$")]


class NewAlert(BaseModel):
    name: Title
    sql: Annotated[str, StringConstraints(min_length=1, max_length=100_000, pattern=r"^[^\x00]*$")]
    column: Short = ""
    """Empty for the first one."""
    compare: Literal["above", "below", "equal", "different"]
    threshold: Annotated[Short, StringConstraints(min_length=1)]
    schedule: Schedule
    zone: Zone
    notify: Notify = Notify()


class NoValue(Exception):
    pass


def as_number(value: str) -> Decimal | None:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def crosses(value: str, compare: str, threshold: str) -> bool:
    number, limit = as_number(value), as_number(threshold)
    if number is None or limit is None:
        if compare in ("above", "below"):
            raise NoValue(f"{(value if number is None else threshold)[:100]} is not a number.")
        return (value == threshold) == (compare == "equal")
    if compare == "above":
        return number > limit
    if compare == "below":
        return number < limit
    return (number == limit) == (compare == "equal")


def pick(result: dict, column: str) -> str:
    """The value in the first row."""
    names = [c["name"] for c in result["columns"]]
    wanted = [i for i, name in enumerate(names) if name.lower() == column.lower()] if column else [0]
    if not names or not wanted:
        raise NoValue(f"The query has no column {column}.")
    if not result["rows"] or result["rows"][0][wanted[0]] is None:
        raise NoValue("The query found no value.")
    return result["rows"][0][wanted[0]]


class Alerts:
    def __init__(self, state) -> None:
        self.state = state
        self.seconds = float(os.environ.get("LAKEDOJO_JOBS_CHECK_SECONDS", "10"))
        self._busy: set[int] = set()
        self._lock = threading.Lock()
        self._places = threading.Semaphore(MAX_AT_ONCE)
        self._closed = threading.Event()

    def open(self) -> None:
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self) -> None:
        self._closed.set()

    def _watch(self) -> None:
        while not self._closed.wait(self.seconds):
            try:
                while alert_id := self._one_that_is_due():
                    with contextlib.suppress(HTTPException):
                        self.start(alert_id)
            except Exception:
                log.exception("Could not check the alerts that are due")

    def _one_that_is_due(self) -> int | None:
        with self.state.pool.connection() as db:
            alert = db.execute(
                """SELECT a.id, schedule, zone FROM alerts a JOIN users u ON u.id = owner_id
                   WHERE next_run_at <= now() AND NOT paused AND u.active
                   ORDER BY next_run_at LIMIT 1 FOR UPDATE OF a SKIP LOCKED"""
            ).fetchone()
            if not alert:
                return None
            db.execute(
                "UPDATE alerts SET next_run_at = %s WHERE id = %s",
                [when(alert["schedule"], alert["zone"]), alert["id"]],
            )
        return alert["id"]

    def start(self, alert_id: int) -> None:
        with self._lock:
            if alert_id in self._busy:
                raise HTTPException(409, "This alert is being checked already.")
            self._busy.add(alert_id)
        threading.Thread(target=self._work, args=[alert_id], daemon=True).start()

    def is_busy(self, alert_id: int) -> bool:
        return alert_id in self._busy

    def _work(self, alert_id: int) -> None:
        try:
            with self._places:
                self.check(alert_id)
        except Exception:
            if not self._closed.is_set():
                log.exception("Could not check an alert")
        finally:
            with self._lock:
                self._busy.discard(alert_id)

    def check(self, alert_id: int) -> None:
        with self.state.pool.connection() as db:
            alert = db.execute("SELECT * FROM alerts WHERE id = %s", [alert_id]).fetchone()
            if not alert:
                return
            owner = person_in(db, alert["owner_id"], alert["workspace_id"])
        state, value, error = "failed", None, None
        try:
            if not owner:
                raise NoValue(LEFT)
            only_reads(alert["sql"])
            result = run_and_record(
                self.state, owner, uuid.uuid4(), alert["sql"], for_job=True, source="alert"
            )
            if result["status"] != "done":
                raise NoValue(result["error"] or "It was stopped.")
            value = pick(result, alert["column_name"])
            state = "raised" if crosses(value, alert["compare"], alert["threshold"]) else "fine"
        except (NoValue, LakeError) as problem:
            error = str(problem)
        with self.state.pool.connection() as db:
            before = db.execute(
                "SELECT state FROM alerts WHERE id = %s AND version = %s FOR UPDATE",
                [alert_id, alert["version"]],
            ).fetchone()
            if not before:
                return  # someone changed or deleted it in the meantime
            db.execute("UPDATE alerts SET state = %s WHERE id = %s", [state, alert_id])
            db.execute(
                "INSERT INTO alert_checks (alert_id, state, value, error) VALUES (%s, %s, %s, %s)",
                [alert_id, state, value, error],
            )
            db.execute(
                """DELETE FROM alert_checks WHERE id IN
                   (SELECT id FROM alert_checks WHERE alert_id = %s ORDER BY id DESC OFFSET %s)""",
                [alert_id, KEEP_CHECKS],
            )
        # Once, and not at every check for as long as it lasts.
        if state != before["state"]:
            self._tell(alert, before["state"], state, value, error)

    def _tell(self, alert: dict, before: str, state: str, value: str | None, error: str | None) -> None:
        limit = f"{SAYS[alert['compare']]} {alert['threshold']}"
        good = state == "fine"
        if good and (before == "new" or not alert["notify"].get("good")):
            return
        title, text = {
            "raised": (f"Alert: {alert['name']}", f"The value is {value}. That is {limit}."),
            "fine": (f"Fine again: {alert['name']}", f"The value is {value}. The alert is for {limit}."),
            "failed": (f"Alert can't be checked: {alert['name']}", ""),
        }[state]
        path = f"/alerts/{alert['id']}"
        self.state.notices.tell(
            alert["owner_id"], alert["notify"], title, text, path, error or "", good, alert["workspace_id"]
        )


def when(schedule: dict, zone: str) -> datetime:
    return next_run(TypeAdapter(Schedule).validate_python(schedule), zone, datetime.now(UTC))


def only_reads(sql: str) -> None:
    if understand(sql).kind != "select":
        raise LakeError("An alert can only read, so it needs a SELECT.")


ALERTS = """
    SELECT a.id, a.name, a.sql, a.column_name AS column, a.compare, a.threshold, a.schedule, a.zone, a.paused,
        CASE WHEN NOT a.paused THEN a.next_run_at END AS next_run_at, a.notify, a.state,
        (SELECT row_to_json(c) FROM (SELECT state, value, error, created_at FROM alert_checks
            WHERE alert_id = a.id ORDER BY id DESC LIMIT 1) c) AS last_check
    FROM alerts a WHERE owner_id = %s AND a.workspace_id = %s"""
LEFT = "Its owner is not in this workspace any more."


def find_alert(db: psycopg.Connection, user: dict, alert_id: int) -> dict:
    alert = db.execute(f"{ALERTS} AND a.id = %s", [*mine(user), alert_id]).fetchone()
    if not alert:
        raise HTTPException(404, "This alert does not exist.")
    return alert


@router.get("")
def list_alerts(user: User, db: Db):
    return db.execute(f"{ALERTS} ORDER BY lower(a.name), a.id", mine(user)).fetchall()


def values(new: NewAlert) -> list:
    try:
        only_reads(new.sql)
    except LakeError as problem:
        raise HTTPException(422, str(problem)) from None
    if new.compare in ("above", "below") and as_number(new.threshold) is None:
        raise HTTPException(422, f"{new.threshold} is not a number.")
    schedule = new.schedule.model_dump(mode="json")
    return [
        new.name, new.sql, new.column, new.compare, new.threshold, Jsonb(schedule), new.zone,
        Jsonb(new.notify.model_dump()), when(schedule, new.zone),
    ]  # fmt: skip


@router.post("", status_code=201)
def create_alert(new: NewAlert, user: Editor, db: Db, request: Request):
    made = db.execute(
        """INSERT INTO alerts (name, sql, column_name, compare, threshold, schedule, zone, notify,
               next_run_at, owner_id, workspace_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        [*values(new), *mine(user)],
    ).fetchone()
    db.commit()  # the check needs to see it
    request.app.state.alerts.start(made["id"])
    return made


@router.get("/{alert_id}")
def show_alert(alert_id: int, user: User, db: Db, request: Request):
    alert = find_alert(db, user, alert_id)
    checks = db.execute(
        "SELECT id, state, value, error, created_at FROM alert_checks WHERE alert_id = %s ORDER BY id DESC",
        [alert_id],
    ).fetchall()
    return alert | {"checks": checks, "busy": request.app.state.alerts.is_busy(alert_id)}


@router.put("/{alert_id}", status_code=204)
def change_alert(alert_id: int, new: NewAlert, user: Editor, db: Db):
    find_alert(db, user, alert_id)
    db.execute(
        """UPDATE alerts SET name = %s, sql = %s, column_name = %s, compare = %s, threshold = %s,
               schedule = %s, zone = %s, notify = %s, next_run_at = %s, state = 'new', version = version + 1
           WHERE id = %s""",
        [*values(new), alert_id],
    )


class Pause(BaseModel):
    paused: bool


@router.put("/{alert_id}/paused", status_code=204)
def pause_alert(alert_id: int, pause: Pause, user: User, db: Db):
    alert = find_alert(db, user, alert_id)
    db.execute(
        "UPDATE alerts SET paused = %s, next_run_at = %s WHERE id = %s",
        [pause.paused, when(alert["schedule"], alert["zone"]), alert_id],
    )


@router.post("/{alert_id}/check", status_code=202)
def check_now(alert_id: int, user: Editor, db: Db, request: Request):
    find_alert(db, user, alert_id)
    request.app.state.alerts.start(alert_id)


@router.delete("/{alert_id}", status_code=204)
def delete_alert(alert_id: int, user: User, db: Db):
    find_alert(db, user, alert_id)
    db.execute("DELETE FROM alerts WHERE id = %s", [alert_id])
