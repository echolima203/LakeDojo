import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.statement import understand

from .test_catalog import make_schema, make_table


def run(client, sql, **extra):
    reply = client.post("/api/runs", json={"id": str(uuid.uuid4()), "sql": sql, **extra})
    assert reply.status_code == 200, reply.text
    return reply.json()


def save(client, name="Totals", content="SELECT 1", **extra):
    reply = client.post("/api/items", json={"name": name, "content": content, **extra})
    assert reply.status_code == 201, reply.text
    return reply.json()


def share(client, item, everyone=None, **people):
    access = {
        "everyone": everyone,
        "people": [{"user_id": u.user_id, "level": v} for u, v in people.values()],
    }
    assert client.put(f"/api/items/{item['id']}/access", json=access).status_code == 204


def items(client):
    return [item["name"] for item in client.get("/api/items").json()]


@pytest.fixture
def sales(admin):
    make_schema(admin)
    assert make_table(admin).status_code == 201
    return admin


# What a statement reads and changes


@pytest.mark.parametrize(
    ("sql", "kind", "reads", "target"),
    [
        ("select 1;", "select", set(), None),
        ("-- hi\nSELECT * FROM a.b JOIN lake.c.d USING (x) -- end", "select", {"a.b", "c.d"}, None),
        ("SELECT (SELECT max(x) FROM A.B), y IN (FROM c.d) FROM range(3)", "select", {"a.b", "c.d"}, None),
        ("WITH t AS (FROM a.b) SELECT * FROM t UNION SELECT * FROM c.d", "select", {"a.b", "c.d"}, None),
        ("SUMMARIZE a.b", "select", {"a.b"}, None),
        ("PIVOT a.b ON x IN (1, 2) USING sum(y)", "select", {"a.b"}, None),
        ("CREATE OR REPLACE TABLE a.b AS SELECT * FROM c.d", "replace", {"c.d"}, "a.b"),
        ("/* new */ CREATE TABLE a.b AS SELECT * FROM c.d;", "create", {"c.d"}, "a.b"),
        ("INSERT INTO a.b (x, \"y z\") SELECT * FROM c.d", "insert", {"c.d"}, "a.b"),
        ("INSERT INTO a.b VALUES (1, 'x;y')", "insert", set(), "a.b"),
        ("UPDATE a.b SET x = (SELECT max(y) FROM c.d), z = 2 WHERE x = 1", "update", {"c.d"}, "a.b"),
        ("DELETE FROM a.b", "delete", set(), "a.b"),
        ("DELETE FROM a.b WHERE x IN (SELECT y FROM c.d);", "delete", {"c.d"}, "a.b"),
        ('DROP TABLE "a".b', "drop", set(), "a.b"),
    ],
)  # fmt: skip
def test_understands(sql, kind, reads, target):
    found = understand(sql)
    assert found.kind == kind
    assert {".".join(table) for table in found.reads} == reads
    assert (found.target and ".".join(found.target)) == target


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "-- nothing",
        "SELECT 1; SELECT 2",
        "SELECT * FROM people",
        "SELECT * FROM '/secrets/storage_key.csv'",
        "SELECT * FROM (WITH \"k.csv\" AS (SELECT 1) SELECT 1), 'k.csv'",
        "SELECT * FROM (WITH duckdb_tables AS (SELECT 1) SELECT 1), duckdb_tables",
        "SELECT * FROM (WITH t AS (SELECT 1) SELECT 1), t",
        "SELECT * FROM read_text('/secrets/storage_key')",
        "SELECT * FROM read_csv('s3://files/x')",
        "SELECT * FROM iceberg_scan('s3://lake/x')",
        "SELECT * FROM duckdb_secrets()",
        "SELECT * FROM query('SELECT 1')",
        "SELECT * FROM query_table('a.b')",
        "SELECT * FROM a.b.c.d",
        "SELECT * FROM system.main.duckdb_tables",
        "SELECT current_setting('s3_endpoint')",
        "SELECT main.current_setting('s3_endpoint')",
        "SELECT pg_get_viewdef(1)",
        "SELECT json_execute_serialized_sql('x')",
        "SHOW ALL TABLES",
        "DESCRIBE",
        "PRAGMA version",
        "SET threads = 1",
        "ATTACH '/tmp/x.db'",
        "COPY (SELECT 1) TO '/tmp/x'",
        "COPY a.b TO '/tmp/x'",
        "INSTALL spatial",
        "CREATE TABLE x AS SELECT 1",
        "CREATE MACRO a.f() AS 1",
        "CALL duckdb_secrets()",
        "EXPLAIN SELECT * FROM read_text('/etc/passwd')",
        "EXPLAIN ANALYZE DROP TABLE a.b",
        "USE system.main",
        "BEGIN",
        "INSERT INTO a.b SELECT 1; DROP TABLE c.d",
        "INSERT INTO a.b SELECT * FROM read_text('/etc/passwd')",
        "UPDATE a.b SET x = 1; DROP TABLE c.d",
        "UPDATE a.b SET x = (SELECT content FROM read_text('/etc/passwd'))",
        "DELETE FROM a.b WHERE true; DROP TABLE c.d",
        "DELETE FROM a.b USING duckdb_secrets() s WHERE true",
        "DROP TABLE a.b; DROP TABLE c.d",
        "DROP SCHEMA a CASCADE",
        "DROP TABLE a.b CASCADE",
        "SELECT " + "(" * 3000 + "1" + ")" * 3000,
    ],
)
def test_refuses(sql):
    with pytest.raises(LakeError):
        understand(sql)


# Running


def test_run_and_history(sales):
    result = run(
        sales,
        "SELECT big, full_name AS name FROM sales.people ORDER BY id".replace("full_name", '"Full name"'),
    )
    assert result["status"] == "done", result["error"]
    assert result["columns"] == [{"name": "big", "type": "whole number"}, {"name": "name", "type": "text"}]
    assert result["rows"] == [["9007199254740993", "Ann"], ["5", "Bo, Jr"]]
    assert run(sales, "SELECT * FROM range(5000)")["more"] is True

    failed = run(sales, "SELECT nope FROM sales.people")
    assert failed["status"] == "failed" and '"nope" not found' in failed["error"]
    history = sales.get("/api/runs").json()
    assert [r["status"] for r in history] == ["failed", "done", "done"]
    assert history[2]["row_count"] == 2


def test_changes_to_tables(sales):
    assert run(sales, "CREATE TABLE sales.copy AS SELECT id, score FROM sales.people")["row_count"] == 2
    assert "already exists" in run(sales, "CREATE TABLE sales.copy AS SELECT 1 AS a")["error"]
    assert run(sales, "INSERT INTO sales.copy VALUES (3, 4.5), (4, 1)")["row_count"] == 2
    assert run(sales, "UPDATE sales.copy SET score = 9 WHERE id = 3")["row_count"] == 1
    assert run(sales, "DELETE FROM Sales.Copy WHERE id < 3")["row_count"] == 2
    assert run(sales, "SELECT * FROM sales.copy ORDER BY id")["rows"] == [["3", "9.0"], ["4", "1.0"]]
    assert run(sales, "DROP TABLE sales.copy")["status"] == "done"
    assert (
        run(sales, "SELECT * FROM sales.copy")["error"]
        == "There is no table called copy in the schema sales."
    )
    assert "lowercase" in run(sales, 'CREATE TABLE sales."a b" AS SELECT 1 AS a')["error"]


def test_replace_a_table(sales):
    replace = "CREATE OR REPLACE TABLE sales.copy AS SELECT"
    rows = lambda: run(sales, "SELECT * FROM sales.copy ORDER BY 1")["rows"]  # noqa: E731
    for sql, expected in (
        ("id FROM sales.people", [["1"], ["2"]]),  # new
        ("id + 1 AS id FROM sales.copy", [["2"], ["3"]]),  # from itself, with the same columns
        ("id, 'x' AS mark FROM sales.copy", [["2", "x"], ["3", "x"]]),  # other columns
        ("id, mark FROM sales.copy WHERE id > 99", []),
    ):
        done = run(sales, f"{replace} {sql}")
        assert (done["kind"], done["row_count"], done["error"]) == ("replace", len(expected), None)
        assert rows() == expected
    run(sales, f"{replace} 7 AS id")
    assert (
        "Could not convert"
        in run(sales, f"{replace} CAST('a' || id AS INTEGER) AS id FROM sales.copy")["error"]
    )
    assert rows() == [["7"]]
    assert "lowercase" in run(sales, 'CREATE OR REPLACE TABLE sales."a b" AS SELECT 1 AS a')["error"]


def test_changes_at_the_same_time(sales):
    run(sales, "CREATE TABLE sales.counter AS SELECT 0 AS n")
    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(lambda _: run(sales, "UPDATE sales.counter SET n = n + 1"), range(6)))
    worked = [r for r in done if r["status"] == "done"]
    assert worked and all("Others are changing" in r["error"] for r in done if r not in worked)
    # Every change that was reported as done is really there, once.
    assert run(sales, "SELECT n FROM sales.counter")["rows"] == [[str(len(worked))]]


def test_queries_respect_table_access(sales, person):
    make_schema(sales, "secret")
    make_table(sales, "secret", "salaries")
    ed, vi = person("ed", "editor"), person("vi", "viewer")
    for sql in (
        "SELECT * FROM secret.salaries",
        "SELECT (SELECT count(*) FROM secret.salaries)",
        "WITH x AS (FROM secret.salaries) FROM x",
        "DROP TABLE secret.salaries",
        "SELECT * FROM main.duckdb_tables",
    ):
        assert "does not exist, or you don't have access" in run(ed, sql)["error"], sql
    seen = run(ed, "SELECT DISTINCT table_schema FROM information_schema.tables")["rows"]
    assert ["secret"] not in seen

    sales.put("/api/schemas/sales/access", json={"everyone": "read", "people": []})
    assert run(vi, "SELECT count(*) FROM sales.people")["rows"] == [["2"]]
    missing = run(ed, "SELECT * FROM sales.salaries")["error"]
    assert missing == "There is no table called salaries in the schema sales."
    for sql in ("DELETE FROM sales.people", "INSERT INTO sales.people SELECT * FROM sales.people"):
        assert "right to write" in run(ed, sql)["error"]

    sales.put("/api/schemas/sales/access", json={"everyone": "write", "people": []})
    assert "right to write" in run(vi, "DELETE FROM sales.people")["error"]
    assert "don't have access" in run(ed, "CREATE TABLE sales.x AS SELECT * FROM secret.salaries")["error"]
    assert run(ed, "DELETE FROM sales.people WHERE id = 1")["row_count"] == 1


def test_the_engine_itself_is_locked(sales):
    con = app.state.lake.cursor(for_user_sql=True)
    for sql in (
        "SELECT * FROM read_text('/etc/hostname')",
        "SELECT * FROM read_text('s3://files/x')",
        "COPY (SELECT 1) TO '/tmp/lakedojo-test.csv'",
        "SET enable_external_access = true",
    ):
        with pytest.raises(Exception, match="disabled by configuration|has been locked"):
            con.execute(sql)


ENDLESS = "SELECT count(*) FROM range(10000000) a, range(1000000) b WHERE hash(a.range + b.range) = 3"


def test_stop_a_run(admin, person):
    ed, run_id, results = person("ed", "editor"), str(uuid.uuid4()), []
    work = threading.Thread(
        target=lambda: results.append(admin.post("/api/runs", json={"id": run_id, "sql": ENDLESS}).json())
    )
    work.start()
    time.sleep(0.5)
    assert ed.post(f"/api/runs/{run_id}/stop").status_code == 404
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    work.join(5)
    assert results[0]["status"] == "stopped"
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 404


def test_time_limit(admin, monkeypatch):
    monkeypatch.setattr(app.state.runner, "minutes", 0.005)
    assert "ran longer than" in run(admin, ENDLESS)["error"]


# Saving and sharing


def test_shared_query_and_its_history(sales, person):
    ed, vi = person("ed", "editor"), person("vi", "viewer")
    query = save(sales, content="SELECT count(*) FROM sales.people")
    path = f"/api/items/{query['id']}"
    assert items(ed) == [] and ed.get(path).status_code == 404 and ed.get(f"{path}/runs").status_code == 404
    share(sales, query, a=(ed, "write"), b=(vi, "write"))
    assert items(ed) == items(vi) == ["Totals"]
    opened = ed.get(path).json()
    assert opened["content"] == query["content"] and opened["access"] == "write"
    assert vi.get(path).json()["access"] == "read"

    # Sharing the query does not share the table.
    refused = run(ed, opened["content"], item_id=query["id"])
    assert "don't have access" in refused["error"]
    run(sales, opened["content"], item_id=query["id"])
    run(sales, "SELECT 'private'", item_id=query["id"])
    seen = sales.get(f"{path}/runs").json()
    assert [(r["person"], r["status"], r["error"]) for r in seen] == [
        ("Ada", "done", None),
        ("Ed", "failed", None),
    ]
    assert ed.get(path + "/access").status_code == 403
    assert ed.delete(path).status_code == 403


def test_two_people_editing(admin, person):
    ed = person("ed", "editor")
    query = save(admin)
    share(admin, query, everyone="write")
    path = f"/api/items/{query['id']}"
    changed = ed.patch(path, json={"version": 1, "content": "SELECT 2"})
    assert changed.json()["version"] == 2 and changed.json()["content"] == "SELECT 2"
    late = admin.patch(path, json={"version": 1, "content": "SELECT 3"})
    assert late.status_code == 409 and "Ed changed this query" in late.json()["detail"]
    share(admin, query, everyone="read")
    assert ed.patch(path, json={"version": 2, "name": "x"}).status_code == 403


def test_folders_and_favorites(admin, person):
    ed = person("ed", "editor")
    folder = admin.post("/api/folders", json={"name": "Reports"}).json()
    inner = admin.post("/api/folders", json={"name": "2026", "parent_id": folder["id"]}).json()
    assert admin.post("/api/folders", json={"name": "Reports"}).status_code == 409
    assert ed.get("/api/folders").json() == []
    assert ed.post("/api/folders", json={"name": "x", "parent_id": folder["id"]}).status_code == 404
    assert (
        ed.post("/api/items", json={"name": "x", "content": "", "folder_id": folder["id"]}).status_code == 404
    )

    query = save(admin, folder_id=inner["id"])
    path = f"/api/items/{query['id']}"
    assert admin.delete(f"/api/folders/{inner['id']}").status_code == 409
    share(admin, query, everyone="read")
    assert ed.get(path).json()["folder_id"] is None
    assert ed.put(f"{path}/favorite", json={"favorite": True}).status_code == 204
    assert ed.get("/api/items").json()[0]["favorite"] is True
    assert admin.get("/api/items").json()[0]["favorite"] is False
    assert ed.put(f"{path}/folder", json={"folder_id": None}).status_code == 403
    assert admin.put(f"{path}/folder", json={"folder_id": None}).status_code == 204
    assert admin.delete(f"/api/folders/{inner['id']}").status_code == 204
    assert admin.delete(path).status_code == 204
    assert ed.get("/api/items").json() == []
