"""Several workspaces: what people make stays in one, and the catalog is opened or closed for each."""

import json
import threading
import time
import uuid

import pytest

from lakedojo.main import app

from .test_catalog import make_schema, make_table, names
from .test_connections import sql
from .test_jobs import DAILY, due, item, job, run, runs
from .test_programs import make_token
from .test_workspace import ENDLESS, items, save, share

HEADER = "X-LakeDojo-Workspace"


def at(client, workspace):
    """The same browser, working in another workspace, as the page does after a switch."""
    client.headers[HEADER] = str(workspace)
    return client


def make(admin, name="Lab", **more):
    reply = admin.post("/api/workspaces", json={"name": name, **more})
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def join(admin, workspace, client, role="editor"):
    reply = admin.put(f"/api/workspaces/{workspace}/members/{client.user_id}", json={"role": role})
    assert reply.status_code == 204, reply.text


@pytest.fixture
def main(admin):
    return admin.get("/api/me").json()["workspace"]


def test_one_to_start_with(admin, person, main):
    me = admin.get("/api/me").json()
    assert (me["role"], me["admin"], me["workspace_name"]) == ("admin", True, "Main")
    assert me["workspaces"] == [{"id": main, "name": "Main"}]
    ed = person("ed", "editor")
    me = ed.get("/api/me").json()
    assert (me["role"], me["admin"], me["manages"], me["workspace"]) == ("editor", False, False, main)
    assert [one["name"] for one in ed.get("/api/workspaces").json()] == ["Main"]


def test_only_admins_make_them(admin, person, main):
    ed = person("ed", "editor")
    assert ed.post("/api/workspaces", json={"name": "Lab"}).status_code == 403
    lab = make(admin)
    assert admin.post("/api/workspaces", json={"name": " lab "}).status_code == 409
    assert admin.patch(f"/api/workspaces/{lab}", json={"name": "main"}).status_code == 409
    assert admin.patch(f"/api/workspaces/{lab}", json={"description": "Tries"}).json()["name"] == "Lab"
    assert [one["name"] for one in admin.get("/api/workspaces").json()] == ["Lab", "Main"]
    assert [one["name"] for one in ed.get("/api/workspaces").json()] == ["Main"]
    assert ed.patch(f"/api/workspaces/{lab}", json={"name": "Mine"}).status_code == 404
    assert ed.patch(f"/api/workspaces/{main}", json={"name": "Mine"}).status_code == 403


def test_people_are_in_some_and_not_in_others(admin, person, main):
    ed = person("ed", "editor")
    lab = make(admin)
    assert at(ed, lab).get("/api/items").status_code == 403
    assert ed.get("/api/items").json()["detail"] == "You are not in this workspace."
    assert ed.post(f"/api/me/workspace/{lab}").status_code == 403
    join(admin, lab, ed, "viewer")
    me = ed.get("/api/me").json()
    assert (me["role"], me["workspace_name"]) == ("viewer", "Lab")
    assert ed.post("/api/schemas", json={"name": "mine"}).status_code == 403, "a viewer here"
    assert at(ed, main).post("/api/schemas", json={"name": "mine"}).status_code == 201, "an editor there"
    # A new tab starts where the person worked last.
    assert ed.post(f"/api/me/workspace/{lab}").status_code == 204
    del ed.headers[HEADER]
    assert ed.get("/api/me").json()["workspace_name"] == "Lab"
    # Out of it again.
    assert admin.delete(f"/api/workspaces/{lab}/members/{ed.user_id}").status_code == 204
    assert ed.get("/api/me").json()["workspace_name"] == "Main"
    assert at(ed, lab).get("/api/items").status_code == 403


def test_an_admin_of_a_workspace_only_chooses_its_members(admin, person, main):
    ed, vic = person("ed", "editor"), person("vic", "viewer")
    person("wil", "editor")
    lab = make(admin)
    assert at(ed, main).get(f"/api/workspaces/{main}/members").status_code == 403
    join(admin, lab, ed, "admin")
    at(ed, lab)
    me = ed.get("/api/me").json()
    assert (me["role"], me["admin"], me["manages"]) == ("editor", False, True)
    listed = ed.get(f"/api/workspaces/{lab}/members").json()
    assert [(one["name"], one["role"], one["admin"]) for one in listed["members"]] == [
        ("Ada", None, True),
        ("Ed", "admin", False),
    ]
    assert [one["name"] for one in listed["others"]] == ["Vic", "Wil"]
    join(ed, lab, vic, "viewer")
    assert at(vic, lab).get("/api/me").json()["role"] == "viewer"
    assert ed.put(f"/api/workspaces/{lab}/members/999999", json={"role": "viewer"}).status_code == 404
    assert ed.put(f"/api/workspaces/{main}/members/{vic.user_id}", json={"role": "admin"}).status_code == 403
    # Nothing that belongs to the whole of LakeDojo.
    for path in ("/api/users", f"/api/workspaces/{lab}/catalog", "/api/backups", "/api/status/overview"):
        assert ed.get(path).status_code in (403, 404), path
    assert ed.post("/api/users", json={"name": "x"}).status_code == 403
    assert ed.post("/api/workspaces", json={"name": "More"}).status_code == 403
    assert ed.request("DELETE", f"/api/workspaces/{lab}", json={"name": "Lab"}).status_code == 403
    assert ed.put(f"/api/workspaces/{lab}/catalog", json={"catalog_open": True}).status_code == 403
    # And nothing of what the others made there.
    secret = save(at(admin, lab), "Secret")
    assert items(ed) == [] and ed.get(f"/api/items/{secret['id']}").status_code == 404


def test_what_people_make_stays_in_its_workspace(admin, person, main):
    ed = person("ed", "editor")
    lab = make(admin)
    join(admin, lab, ed)
    totals = save(at(admin, main), "Totals")
    share(admin, totals, everyone="read")
    admin.post("/api/folders", json={"name": "Reports", "parent_id": None}).raise_for_status()
    nightly = job(admin, totals["id"])
    assert items(at(ed, main)) == ["Totals"]
    for client in (at(admin, lab), at(ed, lab)):
        assert items(client) == []
        assert client.get("/api/folders").json() == [] and client.get("/api/jobs").json() == []
        assert client.get("/api/names").json() == []
        reply = client.get(f"/api/items/{totals['id']}")
        assert (reply.status_code, reply.json()["detail"]) == (404, "This query is in the workspace Main.")
        assert client.get(f"/api/jobs/{nightly}").status_code == 404
        assert client.post(f"/api/jobs/{nightly}/runs").status_code == 404
        assert client.post("/api/jobs", json={"name": "Other", "steps": [totals["id"]]}).status_code >= 400
    # Someone who is not in the other workspace doesn't learn its name.
    hidden = save(at(admin, lab), "Hidden")
    vic = person("vic", "viewer")
    assert (
        vic.get(f"/api/items/{hidden['id']}").json()["detail"]
        == "This item does not exist, or it isn't shared with you."
    )
    # The same names can be used again.
    save(admin, "Totals")
    admin.post("/api/folders", json={"name": "Reports", "parent_id": None}).raise_for_status()
    assert run(at(admin, main), nightly)["status"] == "done"
    with app.state.pool.connection() as db:
        assert {row["workspace_id"] for row in db.execute("SELECT workspace_id FROM runs")} == {main}


def test_sharing_stays_inside(admin, person, main):
    ed, wil = person("ed", "editor"), person("wil", "editor")
    lab = make(admin)
    join(admin, lab, ed)
    made = save(at(ed, lab), "Mine")
    reply = ed.put(
        f"/api/items/{made['id']}/access",
        json={"everyone": None, "people": [{"user_id": wil.user_id, "level": "read"}]},
    )
    assert reply.status_code == 422, "wil is not in Lab"
    assert [one["name"] for one in ed.get("/api/people").json()] == ["Ada", "Ed"]
    join(admin, lab, wil, "viewer")
    share(ed, made, wil=(wil, "read"))
    assert items(at(wil, lab)) == ["Mine"]
    # Leaving ends it, also for what was shared by name.
    admin.delete(f"/api/workspaces/{lab}/members/{wil.user_id}").raise_for_status()
    assert wil.get(f"/api/items/{made['id']}").status_code == 403
    assert at(wil, main).get(f"/api/items/{made['id']}").status_code == 404


def test_the_catalog_is_shared_and_can_be_closed(admin, person, main):
    ed = person("ed", "editor")
    lab = make(admin)
    join(admin, lab, ed)
    make_schema(at(admin, main), everyone="write")
    make_table(admin).raise_for_status()
    made = sql(admin, "CREATE VIEW sales.short AS SELECT count(*) AS n FROM sales.people")
    assert made["status"] == "done", made
    make_schema(admin, "open", everyone="read")
    assert (
        sql(admin, "CREATE VIEW open.through AS SELECT count(*) AS n FROM sales.people")["status"] == "done"
    )
    count = "SELECT count(*) FROM sales.people"
    for client in (at(admin, lab), at(ed, lab)):
        assert names(client) == ["open", "sales"]
        assert sql(client, count)["status"] == "done"
    shown = admin.get(f"/api/workspaces/{lab}/catalog").json()
    assert shown["catalog_open"] is True
    assert shown["schemas"] == [
        {"name": "open", "open": True, "chosen": False},
        {"name": "sales", "open": True, "chosen": False},
    ]
    change = admin.put(f"/api/workspaces/{lab}/catalog", json={"schemas": {"sales": False}})
    assert change.json()["schemas"][1] == {"name": "sales", "open": False, "chosen": True}
    assert admin.put(f"/api/workspaces/{lab}/catalog", json={"schemas": {"nope": False}}).status_code == 404
    # Closed for everyone who works there, also for an admin, and through a view.
    for client in (at(admin, lab), at(ed, lab)):
        assert names(client) == ["open"]
        for text in (count, "SELECT * FROM sales.short", "SELECT * FROM open.through"):
            assert sql(client, text)["status"] == "failed", text
        assert client.get("/api/schemas/sales").status_code == 404
        assert client.get("/api/schemas/sales/tables/people").status_code == 404
        assert client.post("/api/schemas", json={"name": "sales"}).status_code == 409
        assert not any(one["name"] in ("sales", "people", "short") for one in client.get("/api/names").json())
    # And as before in the other workspace.
    for client in (at(admin, main), at(ed, main)):
        assert names(client) == ["open", "sales"]
        assert sql(client, "SELECT * FROM open.through")["status"] == "done"
    # A workspace can also start closed. What someone makes there is open there.
    quiet = make(admin, "Quiet", catalog_open=False)
    join(admin, quiet, ed)
    assert names(at(ed, quiet)) == []
    make_schema(ed, "own")
    assert names(ed) == ["own"] and names(at(ed, main)) == ["open", "own", "sales"]
    admin.put(f"/api/workspaces/{quiet}/catalog", json={"schemas": {"open": True}}).raise_for_status()
    assert names(at(ed, quiet)) == ["open", "own"]
    assert sql(ed, "SELECT * FROM open.through")["status"] == "failed", "sales is closed here"
    admin.put(f"/api/workspaces/{quiet}/catalog", json={"schemas": {"open": None}}).raise_for_status()
    assert names(ed) == ["own"]


def test_jobs_end_when_their_owner_leaves(admin, person, main):
    ed = person("ed", "editor")
    lab = make(admin)
    join(admin, lab, ed)
    query = item(at(ed, lab), "One", "SELECT 1")
    made = job(ed, query, schedule=DAILY)
    assert run(ed, made)["status"] == "done"
    admin.delete(f"/api/workspaces/{lab}/members/{ed.user_id}").raise_for_status()
    due(made)
    for _ in range(100):
        with app.state.pool.connection() as db:
            if db.execute("SELECT FROM job_runs WHERE scheduled AND status = 'failed'").fetchone():
                break
        time.sleep(0.1)
    join(admin, lab, ed, "viewer")
    ended = runs(ed, made, 2)[0]
    assert ended["status"] == "failed" and "not in this workspace any more" in json.dumps(ended), ended


def test_tokens_work_in_their_workspace(admin, person, main, browser):
    ed = person("ed", "editor")
    lab = make(admin)
    join(admin, lab, ed)
    save(at(ed, lab), "In the lab")
    token = make_token(ed)
    assert [one["name"] for one in ed.get("/api/tokens").json()] == ["script"]
    assert at(ed, main).get("/api/tokens").json() == []
    program = browser()
    program.headers["Authorization"] = f"Bearer {token}"
    assert program.post("/api/v1/sql", json={"sql": "SELECT 1"}).status_code == 200
    # It doesn't go elsewhere by asking.
    at(program, main)
    assert program.post("/api/v1/sql", json={"sql": "SELECT 1"}).status_code == 200
    with app.state.pool.connection() as db:
        assert {row["workspace_id"] for row in db.execute("SELECT workspace_id FROM runs")} == {lab}
    admin.delete(f"/api/workspaces/{lab}/members/{ed.user_id}").raise_for_status()
    assert program.post("/api/v1/sql", json={"sql": "SELECT 1"}).status_code == 401


def test_removing_one_takes_what_was_made_in_it(admin, person, main):
    ed = person("ed", "editor")
    assert admin.request("DELETE", f"/api/workspaces/{main}", json={"name": "Main"}).status_code == 409
    lab = make(admin)
    join(admin, lab, ed)
    make_schema(at(ed, lab), "kept")
    made = save(ed, "Gone")
    job(ed, made["id"])
    ed.post(f"/api/me/workspace/{lab}").raise_for_status()
    assert admin.request("DELETE", f"/api/workspaces/{lab}", json={"name": "lab"}).status_code == 422
    assert at(admin, lab).request("DELETE", f"/api/workspaces/{lab}", json={"name": "Lab"}).status_code == 204
    assert admin.get("/api/items").status_code == 403, "the page still asks for the one that is gone"
    del admin.headers[HEADER], ed.headers[HEADER]
    assert ed.get("/api/me").json()["workspace_name"] == "Main"
    assert names(ed) == ["kept"], "the catalog is not in a workspace"
    with app.state.pool.connection() as db:
        for table in ("items", "jobs", "workspace_members"):
            left = db.execute(f"SELECT count(*) AS n FROM {table} WHERE workspace_id = %s", [lab]).fetchone()
            assert left["n"] == 0, table


def test_in_no_workspace(admin, person, main):
    ed = person("ed", "editor")
    admin.delete(f"/api/workspaces/{main}/members/{ed.user_id}").raise_for_status()
    me = ed.get("/api/me")
    assert me.status_code == 200 and me.json()["workspace"] is None and me.json()["workspaces"] == []
    for path in ("/api/items", "/api/schemas", "/api/jobs", "/api/names", "/api/shifu/chats"):
        reply = ed.get(path)
        assert reply.status_code == 403 and "not in a workspace" in reply.json()["detail"], path
    listed = {one["name"]: one for one in admin.get("/api/users").json()}
    assert listed["Ed"]["role"] is None and listed["Ed"]["workspaces"] == []


def test_accounts_show_the_workspaces(admin, person, main):
    ed = person("ed", "viewer")
    lab = make(admin)
    join(admin, lab, ed, "admin")
    listed = {one["name"]: one for one in admin.get("/api/users").json()}
    assert listed["Ed"]["role"] == "viewer"
    assert sorted(one["name"] for one in listed["Ed"]["workspaces"]) == ["Lab", "Main"]
    assert at(admin, lab).get("/api/users").json()[1]["role"] == "admin"
    # Someone new starts in the workspace of the admin who adds them.
    wil = person("wil", "editor")
    assert wil.get("/api/me").json()["workspace_name"] == "Lab"
    # An admin of LakeDojo is in all of them, and stops being so with the role.
    changed = admin.patch(f"/api/users/{wil.user_id}", json={"role": "admin"})
    assert changed.status_code == 200 and at(wil, main).get("/api/me").json()["role"] == "admin"
    admin.patch(f"/api/users/{wil.user_id}", json={"role": "viewer"}).raise_for_status()
    assert wil.get("/api/items").status_code == 403
    assert at(wil, lab).get("/api/me").json()["role"] == "viewer"


def test_running_work_ends_with_the_rights(admin, person, main):
    """A query takes the person's rights when it starts, so it must not go on after they are gone."""
    ed, results = person("ed", "editor"), []

    def start():
        body = {"id": str(uuid.uuid4()), "sql": ENDLESS}
        work = threading.Thread(target=lambda: results.append(ed.post("/api/runs", json=body).json()))
        work.start()
        time.sleep(0.5)
        return work

    work = start()
    admin.delete(f"/api/workspaces/{main}/members/{ed.user_id}").raise_for_status()
    work.join(8)
    assert "your rights changed" in results.pop()["error"]
    join(admin, main, ed)
    work = start()
    join(admin, main, ed, "viewer")
    work.join(8)
    assert "your rights changed" in results.pop()["error"]
    work = start()
    admin.patch(f"/api/users/{ed.user_id}", json={"active": False}).raise_for_status()
    work.join(8)
    assert "your rights changed" in results.pop()["error"]
