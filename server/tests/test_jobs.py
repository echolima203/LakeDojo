import json
import time
from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter

from lakedojo.main import app
from lakedojo.schedule import Schedule, next_run

from .test_catalog import make_schema, make_table

pytestmark = pytest.mark.usefixtures("python")
DAILY = {"every": "day", "time": "06:30"}


@pytest.mark.parametrize(
    ("schedule", "after", "expected"),
    [
        ({"every": "hour", "minute": 15}, "2026-06-01 10:15:00", "2026-06-01 11:15"),
        ({"every": "day", "time": "06:30"}, "2026-06-01 04:29:59", "2026-06-01 04:30"),
        ({"every": "day", "time": "06:30"}, "2026-06-01 04:30:00", "2026-06-02 04:30"),
        # The clocks go forward on 29 March 2026 at 02:00, and back on 25 October at 03:00.
        ({"every": "day", "time": "02:30"}, "2026-03-28 12:00:00", "2026-03-29 01:30"),
        ({"every": "day", "time": "02:30"}, "2026-10-25 00:30:00", "2026-10-26 01:30"),
        ({"every": "week", "time": "09:00", "days": [0, 4]}, "2026-06-01 08:00:00", "2026-06-05 07:00"),
        ({"every": "month", "time": "00:00", "day": 31}, "2026-02-01 12:00:00", "2026-02-27 23:00"),
    ],
)
def test_next_run(schedule, after, expected):
    after = datetime.fromisoformat(after).replace(tzinfo=UTC)
    found = next_run(TypeAdapter(Schedule).validate_python(schedule), "Europe/Paris", after)
    assert found.strftime("%Y-%m-%d %H:%M") == expected


def item(client, name, content, kind="query"):
    reply = client.post("/api/items", json={"kind": kind, "name": name, "content": content})
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def notebook(client, name, *cells):
    made = [
        {"id": f"c{i}", "type": kind, "source": source, "name": ""} for i, (kind, source) in enumerate(cells)
    ]
    return item(client, name, json.dumps({"cells": made}), "notebook")


def job(client, *steps, **options):
    body = {"name": "Nightly", "steps": steps, "schedule": None, "zone": "Europe/Paris", **options}
    reply = client.post("/api/jobs", json=body)
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def ended(client, job_id, run_id):
    for _ in range(300):
        run = client.get(f"/api/jobs/{job_id}/runs/{run_id}").json()
        if run["status"] not in ("waiting", "running"):
            return run
        time.sleep(0.1)
    raise AssertionError("the job does not end")


def run(client, job_id):
    reply = client.post(f"/api/jobs/{job_id}/runs")
    assert reply.status_code == 202, reply.text
    return ended(client, job_id, reply.json()["id"])


def test_steps_in_order(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    first = item(admin, "Copy", "CREATE OR REPLACE TABLE sales.copy AS SELECT * FROM sales.people")
    cells = json.dumps(
        {
            "cells": [
                {"id": "a", "type": "text", "source": "# Report", "name": ""},
                {"id": "b", "type": "sql", "source": "SELECT count(*) AS n FROM sales.copy", "name": "df"},
                {"id": "c", "type": "python", "source": "print('rows', df.n[0])", "name": ""},
            ]
        }
    )
    made = job(admin, first, item(admin, "Report", cells, "notebook"))
    done = run(admin, made)
    assert done["error"] is None and [step["status"] for step in done["steps"]] == ["done", "done"]
    assert done["steps"][1]["cells"][1]["outputs"] == [{"type": "text", "text": "rows 2\n"}]
    assert admin.get("/api/jobs").json()[0]["last_run"]["status"] == "done"
    # It does not touch what the owner sees in the notebook, and its queries are in the history.
    assert admin.get(f"/api/notebooks/{first + 1}/results").json()["cells"] == {}
    assert admin.get("/api/runs").json()[1]["sql"].startswith("CREATE OR REPLACE")


def test_a_failed_step_ends_the_job(admin):
    bad = notebook(admin, "Bad", ("python", "print('before')"), ("python", "1 / 0"), ("python", "2"))
    failed = run(admin, job(admin, bad, item(admin, "After", "SELECT 1")))
    assert failed["status"] == "failed" and "ZeroDivisionError" in failed["error"]
    assert failed["error"].startswith("Bad: ")
    assert [step["status"] for step in failed["steps"]] == ["failed", "skipped"]
    assert len(failed["steps"][0]["cells"]) == 2

    gone = item(admin, "Gone", "SELECT 1")
    made = job(admin, gone)
    admin.delete(f"/api/items/{gone}").raise_for_status()
    assert "was deleted" in run(admin, made)["error"]
    assert "nothing to run" in run(admin, job(admin, notebook(admin, "Empty")))["error"]


def test_stop(admin):
    slow = notebook(admin, "Slow", ("python", "import time; time.sleep(60)"))
    made = job(admin, slow, slow)
    run_id = admin.post(f"/api/jobs/{made}/runs").json()["id"]
    assert admin.post(f"/api/jobs/{made}/runs").status_code == 409
    time.sleep(1)
    assert admin.post(f"/api/jobs/{made}/runs/{run_id}/stop").status_code == 204
    stopped = ended(admin, made, run_id)
    assert stopped["status"] == "stopped" and stopped["seconds"] < 30
    assert [step["status"] for step in stopped["steps"]] == ["stopped", "skipped"]


def due(job_id):
    with app.state.pool.connection() as db:
        db.execute("UPDATE jobs SET next_run_at = now() - interval '3 days' WHERE id = %s", [job_id])


def runs(client, job_id, count):
    for _ in range(100):
        found = client.get(f"/api/jobs/{job_id}/runs").json()
        if len(found) >= count:
            return found
        time.sleep(0.1)
    raise AssertionError("the job was not started")


def test_schedule(admin):
    made = job(admin, item(admin, "One", "SELECT 1"), schedule=DAILY)
    assert admin.get(f"/api/jobs/{made}").json()["next_run_at"] > datetime.now(UTC).isoformat()
    assert admin.get(f"/api/jobs/{made}/runs").json() == []
    due(made)
    [first] = runs(admin, made, 1)
    assert first["scheduled"] and ended(admin, made, first["id"])["status"] == "done"
    # A job that was missed for days runs once.
    assert admin.get(f"/api/jobs/{made}").json()["next_run_at"] > datetime.now(UTC).isoformat()

    admin.put(f"/api/jobs/{made}/paused", json={"paused": True}).raise_for_status()
    due(made)
    time.sleep(1)
    assert len(admin.get(f"/api/jobs/{made}/runs").json()) == 1
    assert admin.get(f"/api/jobs/{made}").json()["next_run_at"] is None
    # What was missed during the pause is not made up for.
    admin.put(f"/api/jobs/{made}/paused", json={"paused": False}).raise_for_status()
    assert admin.get(f"/api/jobs/{made}").json()["next_run_at"] > datetime.now(UTC).isoformat()


def test_skips_when_still_busy(admin):
    made = job(admin, notebook(admin, "Slow", ("python", "import time; time.sleep(60)")), schedule=DAILY)
    run_id = admin.post(f"/api/jobs/{made}/runs").json()["id"]
    due(made)
    assert runs(admin, made, 2)[0]["status"] == "skipped"
    admin.delete(f"/api/jobs/{made}").raise_for_status()
    assert admin.get(f"/api/jobs/{made}/runs/{run_id}").status_code == 404


def test_changes_by_others_need_a_look(admin, person):
    editor = person("ed", "editor")
    shared = item(admin, "Shared", "SELECT 1")
    admin.put(f"/api/items/{shared}/access", json={"everyone": "write", "people": []}).raise_for_status()
    made = job(admin, shared)
    editor.patch(f"/api/items/{shared}", json={"version": 1, "content": "SELECT 2"}).raise_for_status()
    assert "Look at the change" in run(admin, made)["error"]
    body = {"name": "Nightly", "steps": [shared], "schedule": None, "zone": "UTC"}
    admin.put(f"/api/jobs/{made}", json=body).raise_for_status()
    assert run(admin, made)["status"] == "done"


def test_rights(admin, person):
    editor, viewer = person("ed", "editor"), person("vi", "viewer")
    private = item(admin, "Private", "SELECT 1")
    made = job(admin, private)
    for path in (f"/api/jobs/{made}", f"/api/jobs/{made}/runs"):
        assert editor.get(path).status_code == 404
    assert editor.get("/api/jobs").json() == []
    body = {"name": "x", "steps": [private], "schedule": None, "zone": "UTC"}
    assert editor.post("/api/jobs", json=body).status_code == 404
    assert viewer.post("/api/jobs", json=body).status_code == 403
    for wrong in (
        {"zone": "Mars/Base"},
        {"steps": []},
        {"schedule": {"every": "week", "time": "08:00", "days": []}},
    ):
        assert admin.post("/api/jobs", json=body | wrong).status_code == 422
