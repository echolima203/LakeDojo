import re
import uuid
from pathlib import Path

import pytest

from lakedojo import query_log
from lakedojo.main import app

from .test_jobs import item, job
from .test_jobs import run as run_job
from .test_notebooks import notebook, run

SECRET = "SELECT 'salary of Bo' AS private"


def switch(admin, enabled: bool = True) -> dict:
    found = admin.put("/api/query-log/settings", json={"enabled": enabled})
    assert found.status_code == 200, found.text
    return found.json()


def log(admin, **asked) -> list[dict]:
    found = admin.get("/api/query-log", params=asked)
    assert found.status_code == 200, found.text
    return found.json()["queries"]


def ask(client, sql: str, item_id: int | None = None) -> dict:
    body = {"id": str(uuid.uuid4()), "sql": sql, "item_id": item_id}
    return client.post("/api/runs", json=body).json()


def test_only_for_admins(admin, person):
    for client in (person("ed", "editor"), person("vi", "viewer")):
        assert client.get("/api/query-log").status_code == 403
        assert client.get("/api/query-log/settings").status_code == 403
        assert client.put("/api/query-log/settings", json={"enabled": True}).status_code == 403


def test_an_admin_turns_it_on_and_off(admin):
    assert admin.get("/api/query-log/settings").json()["enabled"] is False
    ask(admin, "SELECT 1")
    assert log(admin) == []
    now = switch(admin)
    assert now["enabled"] and now["person"] == "Ada" and now["days"] == 90
    assert switch(admin)["at"] == now["at"], "turning it on twice changes nothing"
    ask(admin, "SELECT 2")
    assert len(log(admin)) == 1
    assert switch(admin, False)["enabled"] is False
    ask(admin, "SELECT 3")
    assert len(log(admin)) == 1, "what was in it stays, and nothing is added"


def test_private_sql_is_not_even_stored(admin, person):
    switch(admin)
    ed = person("ed", "editor")
    assert ask(ed, SECRET)["status"] == "done"
    assert ask(ed, "SELECT CAST('salary of Bo' AS INTEGER)")["status"] == "failed"
    mine = item(ed, "My secret query", SECRET)
    ask(ed, SECRET, mine)
    # Shared with one person is still not with everyone.
    ed.put(
        f"/api/items/{mine}/access",
        json={"everyone": None, "people": [{"user_id": ed.user_id, "level": "read"}]},
    )
    ask(ed, SECRET, mine)
    found = log(admin)
    assert [one["status"] for one in found] == ["done", "done", "failed", "done"]
    assert {one["person"] for one in found} == {"Ed"} and {one["source"] for one in found} == {"sql"}
    assert all(one["sql"] is None and one["name"] is None and one["seconds"] >= 0 for one in found)
    with app.state.pool.connection() as db:
        stored = str(db.execute("SELECT * FROM query_log").fetchall())
    assert "salary" not in stored and "secret" not in stored


def test_shows_the_sql_of_what_everyone_can_read(admin, person):
    switch(admin)
    ed = person("ed", "editor")
    made = item(ed, "Open query", "SELECT 7 AS seven\n")
    ed.put(f"/api/items/{made}/access", json={"everyone": "read", "people": []}).raise_for_status()
    ask(ed, "SELECT 7 AS seven", made)
    ask(ed, "SELECT 8 AS changed", made)
    changed, same = log(admin)
    assert (same["name"], same["sql"]) == ("Open query", "SELECT 7 AS seven\n")
    assert changed["sql"] is None and changed["name"] is None
    ed.delete(f"/api/items/{made}").raise_for_status()
    assert log(admin)[1]["name"] == "Open query", "the log stays as it was"


@pytest.mark.usefixtures("python")
def test_says_where_a_query_came_from(admin):
    switch(admin)
    run(admin, notebook(admin), SECRET, kind="sql")
    run_job(admin, job(admin, item(admin, "Query", "SELECT 1")))
    token = admin.post("/api/tokens", json={"name": "t", "can_change": False}).json()["token"]
    admin.post("/api/v1/sql", json={"sql": SECRET}, headers={"Authorization": f"Bearer {token}"})
    found = log(admin)
    assert [one["source"] for one in found] == ["api", "job", "notebook"]
    assert {one["status"] for one in found} == {"done"}
    assert len(log(admin, source="job")) == 1


def test_filters_and_pages(admin, person, monkeypatch):
    monkeypatch.setattr(query_log, "PAGE", 2)
    switch(admin)
    ed = person("ed", "editor")
    for _ in range(3):
        ask(ed, "SELECT 1")
    ask(admin, "SELECT nothing")
    assert len(log(admin, status="failed")) == 1
    first = admin.get("/api/query-log", params={"person": ed.user_id}).json()
    assert len(first["queries"]) == 2 and first["more"]
    last = first["queries"][-1]
    asked = {"person": ed.user_id, "before": last["started_at"], "before_id": last["id"]}
    rest = admin.get("/api/query-log", params=asked).json()
    assert len(rest["queries"]) == 1 and not rest["more"]
    assert rest["queries"][0]["id"] not in {one["id"] for one in first["queries"]}
    assert admin.get("/api/query-log", params={"before": last["started_at"]}).status_code == 422
    assert admin.get("/api/query-log", params={"source": "other"}).status_code == 422


def test_stays_when_the_workspace_goes(admin):
    switch(admin)
    other = admin.post("/api/workspaces", json={"name": "Other"}).json()["id"]
    there = {"X-LakeDojo-Workspace": str(other)}
    admin.post(
        "/api/runs", json={"id": str(uuid.uuid4()), "sql": "SELECT 1"}, headers=there
    ).raise_for_status()
    assert log(admin, workspace=other)[0]["workspace"] == "Other"
    admin.request("DELETE", f"/api/workspaces/{other}", json={"name": "Other"}).raise_for_status()
    assert [one["workspace"] for one in log(admin)] == [None]


def test_old_ones_are_deleted(admin):
    switch(admin)
    ask(admin, "SELECT 1")
    ask(admin, "SELECT 2")
    newest = log(admin)[0]["id"]
    with app.state.pool.connection() as db:
        db.execute("UPDATE query_log SET started_at = now() - interval '91 days' WHERE id <> %s", [newest])
    query_log.delete_old(app.state)
    assert [one["id"] for one in log(admin)] == [newest]


def test_every_place_that_runs_sql_is_logged():
    """A new place that uses the query engine must come by here, or the log would miss it."""
    places = {
        file.name: len(re.findall(r"runner\.run\(", file.read_text()))
        for file in Path(query_log.__file__).parent.glob("*.py")
    }
    assert {name: count for name, count in places.items() if count} == {
        # The history, a table that a job sends, and the rows of a view on its page in the Catalog,
        # which is not logged, as the rows of a table there are not.
        "workspace.py": 3,
        "table_changes.py": 1,  # What Shifu looks at before it proposes a change.
        "views.py": 1,  # Part of CREATE VIEW, which is in the history.
    }
