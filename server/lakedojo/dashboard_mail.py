"""Sends a dashboard by email on a schedule.

Each person gets the numbers that they would see on the page, with their own access or with the owner's
when the owner chose that. So an email never says more than the dashboard.
"""

import logging
import os
import threading
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .alerts import when
from .api import Db, SignedIn, User, person_in
from .dashboard_letter import values_of, write
from .dashboards import answer, load
from .notices import TRY_AGAIN, NotSent
from .schedule import Schedule, Zone
from .workspace import find_item

router = APIRouter(prefix="/api/dashboards/{item_id}/mail")

MOST_PEOPLE = 100
CANT_OPEN = "{} can't open this dashboard. Share it first."

log = logging.getLogger("lakedojo")


class DashboardMails:
    def __init__(self, state) -> None:
        self.state = state
        self.seconds = float(os.environ.get("LAKEDOJO_JOBS_CHECK_SECONDS", "10"))
        self._closed = threading.Event()

    def open(self) -> None:
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self) -> None:
        self._closed.set()

    def _watch(self) -> None:
        # One dashboard after the other: nobody waits for an email.
        while not self._closed.wait(self.seconds):
            try:
                while not self._closed.is_set() and (item_id := self._one_that_is_due()):
                    self._send_to_all(item_id)
            except Exception:
                if not self._closed.is_set():
                    log.exception("Could not send the dashboards that are due")

    def _one_that_is_due(self) -> int | None:
        with self.state.pool.connection() as db:
            mail = db.execute(
                """SELECT m.item_id, schedule, zone FROM dashboard_mails m
                   JOIN items i ON i.id = item_id JOIN users u ON u.id = i.owner_id
                   WHERE next_run_at <= now() AND NOT paused AND i.deleted_at IS NULL AND u.active
                   ORDER BY next_run_at LIMIT 1 FOR UPDATE OF m SKIP LOCKED"""
            ).fetchone()
            if not mail:
                return None
            db.execute(
                "UPDATE dashboard_mails SET next_run_at = %s WHERE item_id = %s",
                [when(mail["schedule"], mail["zone"]), mail["item_id"]],
            )
        return mail["item_id"]

    def _send_to_all(self, item_id: int) -> None:
        with self.state.pool.connection() as db:
            item = db.execute(
                """SELECT i.name, i.owner_id, i.workspace_id, m.zone, m.problem FROM dashboard_mails m
                   JOIN items i ON i.id = item_id WHERE item_id = %s""",
                [item_id],
            ).fetchone()
            people = db.execute(
                """SELECT u.id, u.name FROM dashboard_mail_people JOIN users u ON u.id = user_id
                   WHERE item_id = %s AND active ORDER BY u.id""",
                [item_id],
            ).fetchall()
        problems, fresh = [], set()
        for one in people:
            with self.state.pool.connection() as db:
                person = person_in(db, one["id"], item["workspace_id"])
            try:
                if not person:
                    raise HTTPException(404)
                self.send(person, item_id, item["zone"], fresh, TRY_AGAIN)
            except HTTPException:
                problems.append(CANT_OPEN.format(one["name"]))
            except NotSent as problem:
                problems.append(str(problem))
                break  # the next one would go wrong in the same way
            except Exception:
                log.exception("Could not send a dashboard")
                problems.append("Something went wrong on the server.")
        problem = " ".join(dict.fromkeys(problems)) or None
        with self.state.pool.connection() as db:
            db.execute(
                """UPDATE dashboard_mails SET problem = %s, sent_at = CASE WHEN %s THEN now() ELSE sent_at END
                   WHERE item_id = %s""",
                [problem, len(problems) < len(people), item_id],
            )
        # Once, and not at every try for as long as it lasts.
        if problem and problem != item["problem"]:
            self.state.notices.tell(
                item["owner_id"],
                {"mail": False},
                f"Not everyone got the dashboard {item['name']}",
                "",
                f"/dashboards/{item_id}",
                problem,
                workspace=item["workspace_id"],
            )

    def send(self, person: dict, item_id: int, zone: str, fresh: set[str], waits=(0,)) -> None:
        """`fresh` has the SQL that already ran for this email, so that it doesn't run for each person."""
        dashboard = load(self.state, person, item_id)
        with self.state.pool.connection() as db:
            item = find_item(db, person, item_id, "read")
            email = db.execute("SELECT email FROM users WHERE id = %s", [person["id"]]).fetchone()["email"]
        values, results = values_of(dashboard.filters, zone), []
        for widget in dashboard.widgets:
            found = answer(self.state, person, item_id, widget.sql, values, widget.sql not in fresh)
            if found["status"] == "done":
                fresh.add(widget.sql)
            results.append(found)
        path = f"/dashboards/{item_id}?workspace={person['workspace']}"
        link = self.state.notices.link(path)
        text, html = write(item["name"], dashboard, results, item["owner"], link, zone)
        for number, wait in enumerate(waits, 1):
            self._closed.wait(wait) if wait else None
            try:
                return self.state.notices.send_mail(email, item["name"], text, "", html)
            except NotSent as problem:
                if not problem.again or number == len(waits):
                    raise


class Plan(BaseModel):
    schedule: Schedule
    zone: Zone
    people: Annotated[set[int], Field(min_length=1, max_length=MOST_PEOPLE)]
    paused: bool = False


def find_own(db: psycopg.Connection, user: dict, item_id: int) -> dict:
    return find_item(db, user, item_id, "manage", "FOR UPDATE OF i", kind="dashboard")


@router.get("")
def show(item_id: int, user: User, db: Db):
    item = find_item(db, user, item_id, "read", kind="dashboard")
    plan = db.execute(
        """SELECT schedule, zone, paused, CASE WHEN NOT paused THEN next_run_at END AS next_run_at, sent_at,
               problem, ARRAY(SELECT user_id FROM dashboard_mail_people WHERE item_id = m.item_id) AS people
           FROM dashboard_mails m WHERE item_id = %s""",
        [item_id],
    ).fetchone()
    return {
        "mail": db.execute("SELECT FROM mail_settings").fetchone() is not None,
        "gets_it": bool(plan) and user["id"] in plan["people"],
        "plan": plan if item["access"] == "manage" else None,
    }


@router.put("", status_code=204)
def save(item_id: int, new: Plan, user: User, db: Db):
    find_own(db, user, item_id)
    if user["role"] == "viewer":
        raise HTTPException(403, "Viewers can't send dashboards.")
    for one in sorted(new.people):
        person = person_in(db, one, user["workspace"])
        if not person:
            raise HTTPException(422, "The list of people is not valid.")
        try:
            find_item(db, person, item_id, "read")
        except HTTPException:
            raise HTTPException(422, CANT_OPEN.format(person["name"])) from None
    schedule = new.schedule.model_dump(mode="json")
    db.execute(
        """INSERT INTO dashboard_mails (item_id, schedule, zone, paused, next_run_at)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (item_id) DO UPDATE SET schedule = excluded.schedule, zone = excluded.zone,
               paused = excluded.paused, next_run_at = excluded.next_run_at, problem = NULL""",
        [item_id, Jsonb(schedule), new.zone, new.paused, when(schedule, new.zone)],
    )
    db.execute("DELETE FROM dashboard_mail_people WHERE item_id = %s", [item_id])
    db.execute(
        "INSERT INTO dashboard_mail_people (item_id, user_id) SELECT %s, unnest(%s::bigint[])",
        [item_id, sorted(new.people)],
    )


@router.delete("", status_code=204)
def stop(item_id: int, user: User, db: Db):
    find_own(db, user, item_id)
    db.execute("DELETE FROM dashboard_mails WHERE item_id = %s", [item_id])


@router.delete("/me", status_code=204)
def leave(item_id: int, user: User, db: Db):
    """Someone who gets it can always stop that."""
    db.execute("DELETE FROM dashboard_mail_people WHERE item_id = %s AND user_id = %s", [item_id, user["id"]])


class Now(BaseModel):
    zone: Zone


@router.post("/me", status_code=204)
def send_me(item_id: int, now: Now, user: SignedIn, request: Request):
    """One email to the person who asks, to see how it looks."""
    state = request.app.state
    with state.pool.connection() as db:
        find_item(db, user, item_id, "read", kind="dashboard")
        if db.execute("SELECT FROM mail_settings").fetchone() is None:
            raise HTTPException(409, "LakeDojo can't send email yet. An admin sets that up.")
    try:
        state.dashboard_mails.send(user, item_id, now.zone, set())
    except NotSent as problem:
        raise HTTPException(502, str(problem)) from None
