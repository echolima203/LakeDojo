"""Databricks, with a stand-in for its workspace."""

import threading
import time
import uuid

import pytest

from lakedojo import remote_databricks

from .fake_databricks import TOKEN, FakeDatabricks
from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run

SETTINGS = {
    "name": "dbx",
    "kind": "databricks",
    "database": "main",
    "username": "/sql/1.0/warehouses/abc123",
    "password": TOKEN,
    "encryption": "none",
}


@pytest.fixture
def workspace():
    fake = FakeDatabricks()
    fake.db.execute("""
        CREATE SCHEMA sales; CREATE SCHEMA hr;
        CREATE TABLE hr."odd""name" AS SELECT 1 AS x;
        CREATE TABLE sales.empty (id bigint, note text, tags int[]);
        CREATE TABLE sales.orders AS SELECT range AS id, (range / 4)::decimal(12, 2) AS amount,
            range::tinyint AS small, 0.5::float AS half, range = 1 AS paid, DATE '2026-02-03' AS day,
            TIMESTAMPTZ '2026-02-03 04:05:06Z' AS made, TIMESTAMP '2026-02-03 04:05:06' AS wall,
            [1, NULL, 3] AS tags, 'é' || range AS note, '\\x01'::blob AS raw
        FROM range(100)""")
    yield fake
    fake.close()


@pytest.fixture
def dbx(admin, workspace):
    reply = admin.post("/api/connections", json=SETTINGS | {"host": "127.0.0.1", "port": workspace.port})
    assert reply.status_code == 201, reply.text
    return workspace


def queries(workspace):
    return [path for method, path in workspace.asked if path == "/api/2.0/sql/statements"]


def test_making_and_looking_starts_no_warehouse(admin, dbx):
    tables = admin.get("/api/connections/dbx/tables").json()
    assert [(t["schema"], t["name"]) for t in tables] == [
        ("hr", "odd`name"),
        ("sales", "empty"),
        ("sales", "orders"),
    ]
    assert tables[0]["sql"] == "SELECT * FROM `main`.`hr`.`odd``name`"
    assert not queries(dbx)


@pytest.mark.parametrize(
    "change, problem",
    [
        ({"password": "wrong"}, "doesn't accept this access token"),
        ({"username": "nope"}, "SQL warehouse nope does not exist"),
        ({"username": "https://example.com/?o=1"}, "not the HTTP path of a SQL warehouse"),
        ({"database": "other"}, "Catalog 'other' does not exist"),
    ],
)
def test_wrong_settings(admin, workspace, change, problem):
    body = SETTINGS | {"host": "127.0.0.1", "port": workspace.port} | change
    reply = admin.post("/api/connections", json=body)
    assert reply.status_code == 422 and problem in reply.json()["detail"]
    assert not queries(workspace)


def test_nothing_listens_there(admin, workspace, monkeypatch):
    monkeypatch.setattr(remote_databricks, "reach", refused)
    reply = admin.post("/api/connections", json=SETTINGS | {"host": "127.0.0.1", "port": 1})
    assert "Connection refused by the test" in reply.json()["detail"]


def refused(host, port):
    raise ConnectionRefusedError(f"Connection refused by the test at {host}:{port}")


def test_types(admin, dbx):
    shown = admin.get("/api/connections/dbx/preview?schema=sales&table=orders").json()
    assert len(shown["rows"]) == 50
    assert [c["type"] for c in shown["columns"]][:2] == ["whole number", "decimal number"]
    assert shown["rows"][1][:10] == [
        "1", "0.25", "1", "0.5", "true", "2026-02-03", "2026-02-03 04:05:06+00", "2026-02-03 04:05:06",
        "[1, null, 3]", "é1",
    ]  # fmt: skip
    empty = admin.get("/api/connections/dbx/preview?schema=sales&table=empty").json()
    assert empty["rows"] == [] and [c["name"] for c in empty["columns"]] == ["id", "note", "tags"]


def test_many_parts_and_the_token(admin, dbx):
    dbx.chunk = 1500
    result = sql(
        admin, "SELECT count(*), sum(n) FROM remote_query('dbx', 'SELECT range AS n FROM range(10000);')"
    )
    assert result["rows"] == [["10000", "49995000"]], result
    assert sum(path.startswith("/storage/") for _, path in dbx.asked) == 7
    # The stand-in for the storage refuses requests with a token.
    assert not dbx.canceled


@pytest.mark.parametrize(
    "query, problem",
    [
        ("DROP TABLE sales.orders", "PARSE_SYNTAX_ERROR"),
        ("DELETE FROM sales.orders", "PARSE_SYNTAX_ERROR"),
        ("SELECT 1) AS a; DROP TABLE sales.orders; SELECT * FROM (SELECT 1", "Only one SELECT"),
    ],
)
def test_only_a_select(admin, dbx, query, problem):
    assert problem in sql(admin, f"FROM remote_query('dbx', '{query}')")["error"]
    assert all(one["sql"].startswith("SELECT * FROM (\n") for one in dbx.statements.values())
    # A semicolon in a text or a comment is fine.
    fine = "SELECT '';'' AS a -- x; y"
    assert sql(admin, f"FROM remote_query('dbx', '{fine}')")["rows"] == [[";"]]


def test_stopping_also_stops_it_there(admin, dbx):
    dbx.waits = 10**6
    number, results = str(uuid.uuid4()), []
    body = {"id": number, "sql": "FROM remote_query('dbx', 'SELECT 1 AS x')"}
    thread = threading.Thread(target=lambda: results.append(admin.post("/api/runs", json=body).json()))
    thread.start()
    while not queries(dbx):
        time.sleep(0.05)
    admin.post(f"/api/runs/{number}/stop")
    thread.join(10)
    assert results[0]["status"] == "stopped" and dbx.canceled == ["s0"]


def test_copy_in_a_job(admin, dbx):
    make_schema(admin)
    copy = "CREATE OR REPLACE TABLE sales.orders AS SELECT * FROM remote_query('dbx', '{}')"
    query = item(admin, "Copy", copy.format("SELECT * FROM `main`.`sales`.`orders`"))
    assert run(admin, job(admin, query))["status"] == "done"
    assert sql(admin, "SELECT count(*), max(tags) FROM sales.orders")["rows"] == [["100", "[1, null, 3]"]]
