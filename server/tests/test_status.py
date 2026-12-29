import threading
import time
import uuid

import pytest

from lakedojo import status
from lakedojo.main import app

from .conftest import NOTEBOOKS
from .test_jobs import item, job
from .test_notebooks import notebook, run

SLOW = "SELECT count(*) FROM range(100000000000) a WHERE a.range % 7 = 3"


def now(client) -> dict:
    found = client.get("/api/status-page")
    assert found.status_code == 200, found.text
    return found.json()


def wait_for(client, kind: str, there: bool = True) -> list[dict]:
    for _ in range(100):
        found = [one for one in now(client)["running"] if one["kind"] == kind]
        if bool(found) == there:
            return found
        time.sleep(0.1)
    raise AssertionError(f"{kind} is {'not ' * there}there")


def test_only_for_admins(admin, person):
    ed = person("ed", "editor")
    assert ed.get("/api/status-page").status_code == 403
    assert ed.delete(f"/api/status-page/query/{uuid.uuid4()}").status_code == 403


def test_a_quick_answer_is_not_lost(server, python):
    for _ in range(300):
        assert app.state.python.overview()["type"] == "overview"


def test_the_parts(admin, python, app_service):
    parts = now(admin)["parts"]
    assert set(parts) == {"engine", "database", "storage", "notebooks", "apps", "disk"}
    assert [part.get("problem") for part in parts.values()] == [None] * 6
    assert parts["database"]["size"] > 0 and parts["disk"]["total"] > parts["disk"]["free"]


def test_a_part_that_is_away_or_stuck(admin, monkeypatch):
    monkeypatch.setattr(app.state.python, "path", "/nowhere")
    monkeypatch.setattr(status, "WAIT_SECONDS", 0.5)
    monkeypatch.setitem(status.CHECKS, "storage", lambda _: time.sleep(3))
    started = time.monotonic()
    parts = now(admin)["parts"]
    assert time.monotonic() - started < 2
    assert "not running" in parts["notebooks"]["problem"] and "No answer" in parts["storage"]["problem"]
    assert parts["database"]["ok"]


def test_stops_a_query_without_showing_it(admin, person):
    ed = person("ed", "editor")
    answers = []
    body = {"id": str(uuid.uuid4()), "sql": SLOW}
    asking = threading.Thread(target=lambda: answers.append(ed.post("/api/runs", json=body).json()))
    asking.start()
    [one] = wait_for(admin, "query")
    assert one["person"] == "Ed" and "range" not in str(one)
    assert admin.delete(f"/api/status-page/query/{one['id']}").status_code == 204
    asking.join(20)
    assert answers[0]["error"] == "An admin stopped this query."
    assert admin.delete(f"/api/status-page/query/{one['id']}").status_code == 404
    assert admin.delete("/api/status-page/query/x").status_code == 404
    assert admin.delete("/api/status-page/other/1").status_code == 404


@pytest.mark.usefixtures("python")
def test_stops_a_job(admin):
    made = job(admin, item(admin, "Slow", SLOW))
    admin.post(f"/api/jobs/{made}/runs").raise_for_status()
    [one] = wait_for(admin, "job")
    assert admin.delete(f"/api/status-page/job/{one['id']}").status_code == 204
    wait_for(admin, "job", there=False)
    assert admin.get(f"/api/jobs/{made}/runs").json()[0]["status"] == "stopped"


@pytest.mark.usefixtures("python")
def test_stops_a_notebook(admin):
    # Notebooks of other tests can still be there.
    before = {one["id"] for one in now(admin)["running"]}
    run(admin, notebook(admin), "x = 1")
    [one] = [one for one in wait_for(admin, "notebook") if one["id"] not in before]
    assert (one["person"], one["language"], one["busy"]) == ("Ada", "python", False)
    assert one["memory"] > 10_000_000
    assert admin.delete(f"/api/status-page/notebook/{one['id']}").status_code == 204
    for _ in range(100):
        if one["id"] not in {left["id"] for left in now(admin)["running"]}:
            return
        time.sleep(0.1)
    raise AssertionError("The notebook is still there")


def test_user_numbers_in_a_small_container(tmp_path):
    source = NOTEBOOKS.read_text().split("\ndef first_uid", 1)[1].split("\n\n\n", 1)[0]
    exec(f"def first_uid{source}", found := {})
    first_uid = found["first_uid"]
    (file := tmp_path / "uid_map").write_text("         0          0 4294967295\n")
    assert first_uid(100_000, file) == 100_000
    file.write_text("         0       1001          1\n         1     100000      65536\n")
    assert first_uid(100_000, file) == 20_000
    assert first_uid(100_000, tmp_path / "none") == 100_000


def test_memory_of_a_container(tmp_path):
    source = NOTEBOOKS.read_text().split("GROUPS = (", 1)[1].split("\ndef used_by", 1)[0]
    exec(f"from pathlib import Path\nGROUPS = ({source}", found := {})
    memory = found["memory"]
    assert memory(tmp_path) == {}
    (tmp_path / "memory.current").write_text("500\n")
    (tmp_path / "memory.max").write_text("max\n")
    (tmp_path / "memory.stat").write_text("anon 1\ninactive_file 100\n")
    assert memory(tmp_path) == {"used": 400, "most": None}
    (tmp_path / "memory.max").write_text("4000\n")
    assert memory(tmp_path) == {"used": 400, "most": 4000}
