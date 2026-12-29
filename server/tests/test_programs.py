import time

import pytest

from lakedojo.main import app

from .helpers import sign_in
from .test_catalog import make_schema, make_table


def make_token(client, **change):
    reply = client.post("/api/tokens", json={"name": "script", "can_change": True} | change)
    assert reply.status_code == 201, reply.text
    return reply.json()["token"]


@pytest.fixture
def program(browser):
    """A program that has only a token, and no cookie."""

    def connect(token):
        client = browser()
        client.headers["Authorization"] = f"Bearer {token}"
        return client

    return connect


def test_sql(admin, program):
    make_schema(admin)
    make_table(admin).raise_for_status()
    client = program(make_token(admin))
    reply = client.post(
        "/api/v1/sql", json={"sql": "SELECT id FROM sales.people WHERE id > $n", "values": {"n": "1"}}
    )
    assert reply.json() | {"seconds": 0} == {
        "status": "done", "error": None, "columns": [{"name": "id", "type": "whole number"}],
        "rows": [["2"]], "row_count": 1, "more": False, "seconds": 0,
    }  # fmt: skip
    assert client.post("/api/v1/sql", json={"sql": "SELEC"}).json()["status"] == "failed"
    done = client.post("/api/v1/sql", json={"sql": "DELETE FROM sales.people WHERE id = 1"}).json()
    assert done["row_count"] == 1
    assert admin.get("/api/runs").json()[0]["sql"].startswith("DELETE")


def test_read_only_token(admin, program):
    make_schema(admin)
    make_table(admin).raise_for_status()
    client = program(make_token(admin, can_change=False))
    assert client.post("/api/v1/sql", json={"sql": "SELECT 1"}).json()["rows"] == [["1"]]
    for sql in (
        "DROP TABLE sales.people",
        "CREATE TABLE sales.x AS SELECT 1 AS a",
        "DELETE FROM sales.people",
    ):
        reply = client.post("/api/v1/sql", json={"sql": sql})
        assert reply.status_code == 403 or reply.json()["status"] == "failed", sql
    assert admin.get("/api/schemas/sales").json()["tables"] == [{"name": "people", "description": ""}]
    assert client.post("/api/v1/jobs/1/runs").status_code == 403


def test_jobs(admin, program, person):
    query = admin.post("/api/items", json={"name": "Totals", "content": "SELECT 1"}).json()["id"]
    job = {"name": "Nightly", "steps": [query], "schedule": None, "zone": "Europe/Paris"}
    admin.post("/api/jobs", json=job).raise_for_status()
    client = program(make_token(admin))
    [found] = client.get("/api/v1/jobs").json()
    assert found["name"] == "Nightly"
    path = f"/api/v1/jobs/{found['id']}/runs"
    run = client.post(path).json()["id"]
    end = time.monotonic() + 15
    while (shown := client.get(f"{path}/{run}").json())["status"] in ("waiting", "running"):
        assert time.monotonic() < end
        time.sleep(0.1)
    assert shown["status"] == "done" and shown["steps"][0]["name"] == "Totals"
    other = program(make_token(person("ed", "editor")))
    assert other.get("/api/v1/jobs").json() == [] and other.post(path).status_code == 404
    assert program(make_token(person("vic", "viewer"))).post(path).status_code == 403


def test_who_gets_in(admin, program, browser, person):
    token = make_token(admin)
    assert token not in admin.get("/api/tokens").text
    assert browser().get("/api/v1/jobs").status_code == 401
    assert admin.get("/api/v1/jobs").status_code == 401, "a cookie is not enough"
    for wrong in ("", "x", token + "x", "lakedojo_"):
        assert program(wrong).get("/api/v1/jobs").status_code == 401
    client = program(token)
    assert client.get("/api/v1/jobs").status_code == 200
    for path in ("/api/me", "/api/tokens", "/api/items", "/api/users"):
        assert client.get(path).status_code == 401, "a token works only for programs"
    [shown] = admin.get("/api/tokens").json()
    assert shown["last_used_at"] and shown["expires_at"]
    assert admin.post("/api/tokens", json={"name": "script"}).status_code == 409

    ed = person("ed", "editor")
    ed.delete(f"/api/tokens/{shown['id']}")
    assert ed.get("/api/tokens").json() == [] and client.get("/api/v1/jobs").status_code == 200
    with app.state.pool.connection() as db:
        db.execute("UPDATE api_tokens SET expires_at = now() - interval '1 second'")
    assert client.get("/api/v1/jobs").status_code == 401
    admin.delete(f"/api/tokens/{shown['id']}").raise_for_status()
    assert admin.get("/api/tokens").json() == []


def test_tokens_end_with_the_account(admin, program, person):
    ed = person("ed", "editor")
    client = program(make_token(ed, days=None))
    assert client.get("/api/v1/jobs").status_code == 200
    admin.patch(f"/api/users/{ed.user_id}", json={"active": False}).raise_for_status()
    assert client.get("/api/v1/jobs").status_code == 401
    # Switched on again, the old tokens stay gone.
    admin.patch(f"/api/users/{ed.user_id}", json={"active": True}).raise_for_status()
    assert client.get("/api/v1/jobs").status_code == 401
    sign_in(ed, "ed")
    client = program(make_token(ed, days=None))
    assert client.get("/api/v1/jobs").status_code == 200
    # A new password from an admin is for when someone else may have had the account.
    admin.patch(f"/api/users/{ed.user_id}", json={"password": "a new password"}).raise_for_status()
    assert client.get("/api/v1/jobs").status_code == 401
