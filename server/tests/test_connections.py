import errno
import threading
import time
import uuid

import psycopg
import pytest

from lakedojo import remote_base
from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.statement import understand

from .test_catalog import make_schema, make_table
from .test_jobs import item, job, run

SERVER = {"host": "localhost", "port": 55432, "username": "reader", "encryption": "none"}
CRM = {"name": "crm", "kind": "postgresql", "database": "crm_test", "password": "hunter2-é' x", **SERVER}


@pytest.fixture(scope="session")
def other_database():
    """A database of someone else, with an account that could also write in one table."""
    where = "host=localhost port=55432 user=lakedojo"
    with psycopg.connect(f"{where} dbname=postgres", autocommit=True) as con:
        con.execute("DROP DATABASE IF EXISTS crm_test")
        con.execute("DROP ROLE IF EXISTS reader")
        con.execute("CREATE DATABASE crm_test")
        con.execute("CREATE ROLE reader LOGIN PASSWORD 'x'")
    with psycopg.connect(f"{where} dbname=crm_test", autocommit=True) as con:
        con.execute(
            """CREATE TYPE mood AS ENUM ('ok', 'bad');
               CREATE TABLE orders (id bigint, amount numeric(12, 2), day date, made timestamptz,
                   paid boolean, note text, tags text[],
                   extra jsonb, code uuid, how mood, free numeric, raw bytea, t time);
               INSERT INTO orders VALUES
                 (9007199254740993, 12.50, '2026-01-31', '2026-01-31 10:00+02', true, 'é "x"', '{a,b}',
                    '{"k": 1}', '00000000-0000-0000-0000-000000000001', 'ok', 1.25, '\\x01', '10:11'),
                 (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL);
               CREATE TABLE secret (x int);
               CREATE SCHEMA "Odd one"; CREATE VIEW "Odd one"."My ""new"" view" AS SELECT 1 AS "A b";
               GRANT USAGE ON SCHEMA "Odd one" TO reader;
               GRANT ALL ON orders, "Odd one"."My ""new"" view" TO reader;"""
        )


@pytest.fixture
def crm(admin, other_database):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=CRM)
    assert reply.status_code == 201, reply.text
    return reply.json()


def sql(client, text):
    return client.post("/api/runs", json={"id": str(uuid.uuid4()), "sql": text}).json()


def test_password_is_kept_safe(admin, crm):
    assert "password" not in crm
    assert "hunter2" not in admin.get("/api/connections/crm").text + admin.get("/api/connections").text
    with app.state.pool.connection() as db:
        saved = bytes(db.execute("SELECT password FROM connections").fetchone()["password"])
    assert b"hunter2" not in saved
    assert app.state.vault.unlock(saved) == CRM["password"]
    with pytest.raises(LakeError, match="enter it again"):
        app.state.vault.unlock(saved[:-5] + b"abcd=")


def test_password_goes_nowhere_else(admin, crm):
    same = {key: crm[key] for key in ("host", "port", "database", "username", "encryption")}
    assert admin.put("/api/connections/crm", json=same).status_code == 200
    for change in ({"host": "127.0.0.1"}, {"port": 1}, {"username": "lakedojo"}, {"encryption": "required"}):
        reply = admin.put("/api/connections/crm", json=same | change)
        assert (reply.status_code, "password again" in reply.text) == (422, True)
    moved = same | {"host": "127.0.0.1", "password": "new"}
    assert admin.put("/api/connections/crm", json=moved).json()["host"] == "127.0.0.1"


def test_only_working_connections_are_saved(admin, crm):
    reply = admin.post("/api/connections", json=CRM | {"name": "other", "port": 1})
    assert reply.status_code == 422 and "Can't connect to other" in reply.text
    assert "hunter2" not in reply.text
    reply = admin.post("/api/connections", json=CRM | {"name": "other", "database": "nothing"})
    assert "does not exist" in reply.json()["detail"]
    # This server has no encryption, so asking for it must not quietly do without.
    reply = admin.post("/api/connections", json=CRM | {"name": "other", "encryption": "required"})
    assert reply.status_code == 422 and "SSL" in reply.text
    assert admin.post("/api/connections", json=CRM).status_code == 409


def test_who_may_use_it(admin, crm, person):
    ed, vic = person("ed", "editor"), person("vic", "viewer")
    query = "SELECT id FROM remote_query('crm', 'SELECT id FROM orders')"
    assert ed.get("/api/connections").json() == []
    assert ed.get("/api/connections/crm/tables").status_code == 404
    assert "no connection called crm" in sql(ed, query)["error"]
    assert ed.post("/api/connections", json=CRM).status_code == 403
    path = "/api/connections/crm/access"
    write = {"everyone": None, "people": [{"user_id": vic.user_id, "level": "write"}]}
    assert admin.put(path, json=write).status_code == 422
    write["people"][0]["level"] = "read"
    assert admin.put(path, json=write).status_code == 204
    assert sql(vic, query)["row_count"] == 2 and "no connection" in sql(ed, query)["error"]
    admin.put(path, json={"everyone": "read", "people": []})
    seen = ed.get("/api/connections/crm").json()
    assert seen["access"] == "read" and not {"host", "username", "port"} & set(seen)
    for reply in (ed.put("/api/connections/crm", json=CRM), ed.delete("/api/connections/crm"), ed.get(path)):
        assert reply.status_code == 403
    assert admin.delete("/api/connections/crm").status_code == 204
    assert "no connection" in sql(admin, query)["error"]


def test_tables_and_preview(admin, crm):
    tables = admin.get("/api/connections/crm/tables").json()
    assert [(t["schema"], t["name"]) for t in tables] == [("Odd one", 'My "new" view'), ("public", "orders")]
    odd = {"schema": "Odd one", "table": 'My "new" view'}
    assert admin.get("/api/connections/crm/preview", params=odd).json() == {
        "columns": [{"name": "A b", "type": "whole number"}],
        "rows": [["1"]],
    }
    hidden = {"schema": "public", "table": "secret"}
    assert admin.get("/api/connections/crm/preview", params=hidden).status_code == 404


def test_types(admin, crm):
    result = sql(admin, "SELECT * FROM remote_query('crm', 'SELECT * FROM orders ORDER BY id DESC;')")
    assert result["error"] is None
    assert [column["type"] for column in result["columns"]] == [
        "whole number", "decimal number", "date", "date and time", "yes/no", "text", "text", "text", "text",
        "text", "decimal number", "blob", "text",
    ]  # fmt: skip
    assert result["rows"][0] == [
        "9007199254740993", "12.50", "2026-01-31", "2026-01-31 08:00:00+00", "true", 'é "x"', '["a", "b"]',
        '{"k": 1}', "00000000-0000-0000-0000-000000000001", "ok", "1.25", "\\x01", "10:11:00",
    ]  # fmt: skip
    assert result["rows"][1] == ["2"] + [None] * 12


def test_large_results_and_same_names(admin, crm):
    result = sql(
        admin,
        """WITH r AS (FROM remote_query('crm', 'SELECT n, n AS n, n % 7 FROM generate_series(1, 50001) n'))
           SELECT count(*), sum(n), sum(n_2), 
               (SELECT count(*) FROM remote_query('crm', 'SELECT 1 WHERE false'))
           FROM r""",
    )
    assert result["error"] is None
    assert result["rows"] == [["50001", "1250075001", "1250075001", "0"]]


def test_never_writes(admin, crm):
    for query in (
        "DELETE FROM orders",
        "SELECT 1; DELETE FROM orders",
        "SELECT 1; COMMIT; DELETE FROM orders",
        "WITH gone AS (DELETE FROM orders RETURNING id) SELECT * FROM gone",
        "SELECT set_config(''transaction_read_only'', ''off'', false)",
        "SELECT pg_catalog.lo_create(0)",
        "SELECT * FROM orders FOR UPDATE",
        "",
    ):
        result = sql(admin, f"SELECT * FROM remote_query('crm', '{query}')")
        assert result["status"] == "failed" and result["error_quotes_data"], query
    assert sql(admin, "FROM remote_query('crm', 'SELECT count(*) FROM orders')")["rows"] == [["2"]]


def test_what_remote_query_accepts():
    found = understand("CREATE TABLE a.b AS FROM remote_query('crm', $$SELECT 'x'$$) JOIN a.c USING (x)")
    assert found.remote == {("crm", "SELECT 'x'")} and found.reads == {("a", "c")}
    for wrong in (
        "remote_query('crm')",
        "remote_query('crm', 'a' || 'b')",
        "remote_query(crm, 'SELECT 1')",
        "remote_query('crm', 1)",
        "remote_query(connection := 'crm', query := 'SELECT 1')",
        "remote_query('crm', (SELECT 'x'))",
    ):
        with pytest.raises(LakeError, match="remote_query needs"):
            understand(f"SELECT * FROM {wrong}")


def test_copied_by_a_job(admin, crm):
    make_schema(admin)
    copy = """CREATE OR REPLACE TABLE sales.orders AS
        SELECT id, amount, day, made, note FROM remote_query('crm', 'SELECT * FROM public.orders')"""
    job_id = job(admin, item(admin, "Copy", copy))
    for _ in range(2):
        assert run(admin, job_id)["error"] is None
    table = admin.get("/api/schemas/sales/tables/orders").json()
    assert table["row_count"] == 2 and table["columns"][1]["type"] == "decimal number"
    make_table(admin).raise_for_status()
    joined = "SELECT count(*) FROM sales.people JOIN remote_query('crm', 'TABLE orders') o USING (id)"
    assert sql(admin, joined)["rows"] == [["1"]]


def test_stop(admin, crm):
    run_id, done = str(uuid.uuid4()), {}
    slow = "SELECT * FROM remote_query('crm', 'SELECT pg_sleep(30)')"

    def work():
        done.update(admin.post("/api/runs", json={"id": run_id, "sql": slow}).json())

    thread = threading.Thread(target=work)
    started = time.monotonic()
    thread.start()
    time.sleep(1)
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    thread.join(15)
    assert done["status"] == "stopped" and time.monotonic() - started < 10


def test_a_name_with_two_addresses_gives_the_useful_error(monkeypatch):
    def refuse(address, timeout, *, all_errors):
        raise ExceptionGroup(
            "create_connection failed",
            [
                OSError(errno.ECONNREFUSED, "Connection refused"),
                OSError(errno.ENETUNREACH, "Network is unreachable"),
            ],
        )

    monkeypatch.setattr(remote_base.socket, "create_connection", refuse)
    with pytest.raises(OSError, match="Connection refused"):
        remote_base.reach("host.docker.internal", 1433)
