"""The step of a job that sends a table to another PostgreSQL database. The data is made up."""

import datetime as dt
import logging
import threading
import time
from decimal import Decimal

import psycopg
import pytest

from lakedojo import postgres_writer, remote_supabase
from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.remote import Remote

from . import test_supabase as supabase
from .test_catalog import make_schema
from .test_connections import CRM, sql
from .test_jobs import ended, item, job, run
from .tls_door import make_certificates, open_door

SERVER = "host=localhost port=55432"
PASSWORD = "writer-é' x"
OUT = {
    "name": "app",
    "kind": "postgresql",
    "host": "localhost",
    "port": 55432,
    "database": "send_test",
    "username": "sender",
    "password": PASSWORD,
    "encryption": "none",
    "write_schemas": ["public", "Final data"],
}
SEND = {"from_schema": "sales", "from_table": "done", "connection": "app", "to_schema": "public"}
SEND |= {"to_table": "orders", "mode": "replace", "key": []}
UPDATE = SEND | {"mode": "update", "key": ["id"]}
project = supabase.project


@pytest.fixture(scope="session")
def outside():
    """A database of an app, which reads as `reader_app` through a policy. LakeDojo writes as `sender`."""
    with psycopg.connect(f"{SERVER} user=lakedojo dbname=postgres", autocommit=True) as con:
        con.execute("DROP DATABASE IF EXISTS send_test")
        con.execute("DROP ROLE IF EXISTS sender")
        con.execute("DROP ROLE IF EXISTS reader_app")
        con.execute("CREATE DATABASE send_test")
        con.execute("CREATE ROLE sender LOGIN BYPASSRLS PASSWORD 'x'")
        con.execute("CREATE ROLE reader_app LOGIN")
    with psycopg.connect(f"{SERVER} user=lakedojo dbname=send_test", autocommit=True) as con:
        yield con


@pytest.fixture
def there(outside, admin):
    """The table with its policy, permissions and indexes, and two old rows."""
    outside.execute(
        """DROP SCHEMA public CASCADE; CREATE SCHEMA public; DROP SCHEMA IF EXISTS "Final data" CASCADE;
           CREATE SCHEMA "Final data"; DROP SCHEMA IF EXISTS closed CASCADE; CREATE SCHEMA closed;
           GRANT USAGE ON SCHEMA public, "Final data", closed TO sender, reader_app;
           CREATE TABLE orders (id bigint PRIMARY KEY, total numeric(18, 4), day date, made timestamptz,
               note text, owner text DEFAULT 'eva');
           CREATE INDEX orders_day ON orders (day);
           ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
           CREATE POLICY own ON orders FOR SELECT TO reader_app USING (owner = 'eva');
           GRANT SELECT ON orders TO reader_app;
           GRANT SELECT, INSERT, UPDATE, DELETE ON orders TO sender;
           INSERT INTO orders VALUES (1, 1, '2020-01-01', '2020-01-01 00:00+00', 'old', 'eva'),
               (2, 2, '2020-01-02', '2020-01-02 00:00+00', 'old', 'tom')"""
    )
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=OUT)
    assert reply.status_code == 201, reply.text
    make_schema(admin)
    return outside


def done(client, select: str, name: str = "done") -> None:
    made = sql(client, f"CREATE OR REPLACE TABLE sales.{name} AS {select}")
    assert made["status"] == "done", made["error"]


ROWS = """SELECT * FROM (VALUES
    (2::BIGINT, 12345678901234.5678::DECIMAL(18, 4), DATE '2026-02-28',
        TIMESTAMPTZ '2026-01-31 10:00:00.123456+02', 'a' || chr(9) || 'b\\N' || chr(10) || '\\.é"'),
    (9007199254740993, 0.1, DATE '0044-03-15', TIMESTAMPTZ '2026-07-01 00:00:00+00', ''),
    (4, NULL, NULL, NULL, NULL)) t(id, total, day, made, note)"""


def orders(con, columns: str = "id, total, day, made AT TIME ZONE 'UTC', note") -> list[tuple]:
    return con.execute(f"SELECT {columns} FROM orders ORDER BY id").fetchall()


def fails(client, send: dict = SEND) -> str:
    """The error of a run that fails."""
    found = run(client, job(client, send))
    assert found["status"] == "failed", found
    assert found["steps"][-1]["rows_sent"] is None
    return found["steps"][-1]["error"]


def what_it_is(con) -> list:
    """The table itself, and everything that hangs on it."""
    return [
        con.execute(query).fetchall()
        for query in (
            "SELECT oid, relacl::text, relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid = 'orders'::regclass",
            "SELECT oid, polname, polroles, pg_get_expr(polqual, polrelid) FROM pg_policy",
            "SELECT indexrelid, pg_get_indexdef(indexrelid) FROM pg_index "
            "WHERE indrelid = 'orders'::regclass",
            "SELECT attname, atttypid, atttypmod FROM pg_attribute WHERE attrelid = 'orders'::regclass",
        )
    ]


def test_replace_all_rows(admin, there):
    done(admin, ROWS)
    before = what_it_is(there)
    made = job(admin, SEND)
    found = run(admin, made)
    (step,) = found["steps"]
    assert (found["status"], step["kind"], step["rows_sent"]) == ("done", "send", 3), found["error"]
    assert step["seconds"] > 0
    assert step["cells"][0]["outputs"][0]["text"] == "3 rows sent. They replaced the 2 that were there."
    assert orders(there) == [
        (
            2,
            Decimal("12345678901234.5678"),
            dt.date(2026, 2, 28),
            dt.datetime(2026, 1, 31, 8, 0, 0, 123456),
            'a\tb\\N\n\\.é"',
        ),
        (4, None, None, None, None),
        (
            9007199254740993,
            Decimal("0.1000"),
            dt.date(44, 3, 15),
            dt.datetime(2026, 7, 1),
            "",
        ),
    ]
    assert what_it_is(there) == before
    assert admin.get(f"/api/jobs/{made}/runs").json()[0]["rows_sent"] == 3
    # The app still sees only what its policy allows.
    there.execute("UPDATE orders SET owner = 'tom' WHERE id = 4")
    with psycopg.connect(f"{SERVER} user=reader_app dbname=send_test") as reader:
        assert reader.execute("SELECT count(*) FROM orders").fetchone() == (2,)


def test_update_by_key(admin, there):
    there.execute(
        """CREATE TABLE seen (what text); GRANT INSERT ON seen TO sender;
           CREATE FUNCTION note() RETURNS trigger LANGUAGE plpgsql AS
               $$BEGIN INSERT INTO seen VALUES (TG_OP || NEW.id); RETURN NEW; END$$;
           CREATE TRIGGER noted AFTER INSERT OR UPDATE ON orders FOR EACH ROW EXECUTE FUNCTION note()"""
    )
    done(admin, "SELECT 2::BIGINT AS id, 'new' AS note UNION ALL SELECT 3, 'more'")
    made = job(admin, UPDATE)
    (step,) = run(admin, made)["steps"]
    assert step["cells"][0]["outputs"][0]["text"] == "2 rows sent. 1 new, 1 updated, 0 already the same."
    # Rows that were not sent stay, and so do columns that LakeDojo doesn't have.
    found = orders(there, "id, note, total, owner")
    assert found == [(1, "old", 1, "eva"), (2, "new", 2, "tom"), (3, "more", None, "eva")]
    (step,) = run(admin, made)["steps"]
    assert "0 new, 0 updated, 2 already the same" in step["cells"][0]["outputs"][0]["text"]
    assert sorted(there.execute("SELECT * FROM seen").fetchall()) == [("INSERT3",), ("UPDATE2",)]


def test_the_key(admin, there):
    there.execute('CREATE TABLE "Final data"."Two keys" (a int, "B" text, n int)')
    there.execute('GRANT ALL ON "Final data"."Two keys" TO sender')
    there.execute("""INSERT INTO "Final data"."Two keys" VALUES (1, 'x', 0), (1, 'y', 0)""")
    two = UPDATE | {"to_schema": "Final data", "to_table": "Two keys", "key": ["a", "B"]}
    done(admin, "SELECT 1 AS a, 'x' AS b, 5 AS n UNION ALL SELECT 2, 'x', 6")
    assert run(admin, job(admin, two))["status"] == "done"
    found = there.execute('SELECT * FROM "Final data"."Two keys" ORDER BY 1, 2').fetchall()
    assert found == [(1, "x", 5), (1, "y", 0), (2, "x", 6)]
    done(admin, "SELECT 1 AS a, 'z' AS b, 1 AS n", "one")
    error = fails(admin, two | {"key": ["a"], "from_table": "one"})
    assert "Several rows of Final data.Two keys have the same a" in error
    done(admin, "SELECT 1 AS a, 'x' AS b, 5 AS n UNION ALL SELECT 1, 'x', 6")
    assert "same a, B" in fails(admin, two)
    done(admin, "SELECT 1 AS a, NULL::VARCHAR AS b, 5 AS n")
    assert "a, B is empty" in fails(admin, two)
    assert "The key c is not in both" in fails(admin, two | {"key": ["c"]})
    for key in ([], ["a", "a"]):
        body = {"name": "x", "steps": [two | {"key": key}], "schedule": None, "zone": "UTC"}
        assert admin.post("/api/jobs", json=body).status_code == 422


@pytest.mark.parametrize("send", [SEND, UPDATE], ids=["replace", "update"])
def test_fails_halfway(admin, there, send):
    """The last of many rows is refused, when the others have been written already."""
    there.execute("ALTER TABLE orders ADD CONSTRAINT small CHECK (id < 60000)")
    before = orders(there), what_it_is(there)
    done(admin, "SELECT range + 1 AS id, 'new' AS note FROM range(60000)")
    send = send if send["mode"] == "update" else send | {"to_table": "plain"}
    if send["mode"] == "replace":
        there.execute(
            """CREATE TABLE plain (id bigint PRIMARY KEY CHECK (id < 60000), note text);
               GRANT ALL ON plain TO sender; INSERT INTO plain VALUES (1, 'old')"""
        )
    assert "violates check constraint" in fails(admin, send)
    assert (orders(there), what_it_is(there)) == before
    if send["mode"] == "replace":
        assert there.execute("SELECT * FROM plain").fetchall() == [(1, "old")]


def test_connection_lost_halfway(admin, there, monkeypatch):
    done(admin, "SELECT range AS id, 'new' AS note FROM range(50000)")
    insert = postgres_writer.Writer._insert

    def lose(self, *args):
        insert(self, *args)
        there.execute("SELECT pg_terminate_backend(%s)", [self.con.info.backend_pid])
        return self.con.execute("SELECT 1").rowcount

    monkeypatch.setattr(postgres_writer.Writer, "_insert", lose)
    before = orders(there)
    assert "app: " in fails(admin, UPDATE)
    assert orders(there) == before
    # Lost while it saves, nobody can know.
    monkeypatch.setattr(postgres_writer.Writer, "_insert", insert)
    commit = postgres_writer.Writer._commit

    def lose_then_save(self, target):
        there.execute("SELECT pg_terminate_backend(%s)", [self.con.info.backend_pid])
        commit(self, target)

    monkeypatch.setattr(postgres_writer.Writer, "_commit", lose_then_save)
    assert "Either all rows were saved in public.orders or none" in fails(admin, UPDATE)


def test_readers_see_all_or_nothing(admin, there, monkeypatch):
    """Others can read all the time, and see the old rows until the new ones are all there."""
    there.execute("CREATE TABLE big (id bigint PRIMARY KEY, run int); GRANT ALL ON big TO sender")
    there.execute("INSERT INTO big SELECT n, 0 FROM generate_series(1, 30000) n")
    done(admin, "SELECT range AS id, 1 AS run FROM range(40000)")
    seen, stop = set(), threading.Event()

    def look():
        with psycopg.connect(f"{SERVER} user=lakedojo dbname=send_test", autocommit=True) as con:
            con.execute("SET lock_timeout = '200ms'")
            while not stop.is_set():
                seen.add(con.execute("SELECT count(*), min(run), max(run) FROM big").fetchone())

    commit = postgres_writer.Writer._commit

    def slow(self, target):
        time.sleep(0.5)
        commit(self, target)
        time.sleep(0.3)

    monkeypatch.setattr(postgres_writer.Writer, "_commit", slow)
    reader = threading.Thread(target=look)
    reader.start()
    try:
        assert run(admin, job(admin, SEND | {"to_table": "big"}))["status"] == "done"
    finally:
        stop.set()
        reader.join()
    assert seen == {(30000, 0, 0), (40000, 1, 1)}


def test_stop(admin, there):
    done(admin, "SELECT range AS id, 'new' AS note FROM range(1000)")
    before = orders(there)
    with psycopg.connect(f"{SERVER} user=lakedojo dbname=send_test") as other:
        other.execute("LOCK TABLE orders IN ROW EXCLUSIVE MODE")
        made = job(admin, UPDATE)
        run_id = admin.post(f"/api/jobs/{made}/runs").json()["id"]
        for _ in range(100):
            if there.execute("SELECT 1 FROM pg_locks WHERE NOT granted").fetchone():
                break
            time.sleep(0.1)
        admin.post(f"/api/jobs/{made}/runs/{run_id}/stop")
        assert ended(admin, made, run_id)["status"] == "stopped"
    assert orders(there) == before


def test_waits_only_so_long(admin, there, monkeypatch):
    monkeypatch.setattr(postgres_writer, "LOCK_SECONDS", 1)
    done(admin, "SELECT 1 AS id, 'new' AS note")
    with psycopg.connect(f"{SERVER} user=lakedojo dbname=send_test") as other:
        other.execute("UPDATE orders SET note = 'app' WHERE id = 1")
        assert "another program is writing" in fails(admin, UPDATE)


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        ("numeric(18, 4)", "1.5::DOUBLE", "CAST(x AS DECIMAL(18,4))"),
        (
            "numeric(10, 2)",
            "1.234::DECIMAL(10, 3)",
            "1 value in x would be cut or rounded to fit in numeric(10,2)",
        ),
        ("numeric(4, 2)", "123.4::DECIMAL(10, 2)", "too large for numeric(4,2)"),
        ("integer", "3000000000", "out of range"),
        ("integer", "'1'", "x is VARCHAR in LakeDojo and integer there"),
        ("real", "1.1::DOUBLE", "x is DOUBLE"),
        ("timestamptz", "TIMESTAMP '2026-01-01'", "x AT TIME ZONE 'UTC'"),
        ("timestamp(0)", "TIMESTAMP '2026-01-01 00:00:00.5'", "cut or rounded"),
        ("date", "TIMESTAMP '2026-01-01'", "x is TIMESTAMP"),
        ("varchar(3)", "'abcd'", "such as abcd"),
        ("uuid", "'no'", "invalid input syntax for type uuid"),
        ("jsonb", "'{'", "invalid input syntax for type json"),
        ("text[]", "'a'", "can't fill that type"),
        ("text NOT NULL", "NULL::VARCHAR", "null value in column"),
        ("text", "[1, 2]", "x is INTEGER[]"),
        ("int GENERATED ALWAYS AS (id + 1) STORED", "1", "worked out by PostgreSQL itself"),
    ],
)
def test_what_does_not_fit(admin, there, kind, value, expected):
    there.execute(f"CREATE TABLE fits (id int, x {kind}); GRANT ALL ON fits TO sender")
    there.execute("INSERT INTO fits (id) VALUES (7)") if "NOT NULL" not in kind else None
    before = there.execute("SELECT * FROM fits").fetchall()
    done(admin, f"SELECT 1 AS id, {value} AS x")
    assert expected in fails(admin, SEND | {"to_table": "fits"})
    assert there.execute("SELECT * FROM fits").fetchall() == before


def test_every_kind(admin, there):
    there.execute(
        """CREATE TYPE mood AS ENUM ('ok', 'bad');
           CREATE TABLE kinds (id int GENERATED ALWAYS AS IDENTITY, a boolean, b real, c double precision,
               d numeric, e time, f timestamp, g bytea, h uuid, i json, j jsonb, k mood, l char(4),
               m varchar(3), n smallint, o numeric(38, 10));
           GRANT ALL ON kinds TO sender"""
    )
    done(
        admin,
        """SELECT 5 AS id, true AS a, 0.1::FLOAT AS b, 0.1::DOUBLE + 0.2::DOUBLE AS c,
               1.10::DECIMAL(5, 2) AS d, TIME '10:11:12.5' AS e, TIMESTAMP '2026-01-01 00:00:00.000001' AS f,
               '\\x00\\xFFa'::BLOB AS g, 'a0000000-0000-0000-0000-000000000001' AS h, '{"b": 1.10}' AS i,
               '{"b": 1.10}' AS j, 'ok' AS k, 'ab' AS l, 'abc' AS m, -5 AS n,
               1234567890123456789012345678.0123456789::DECIMAL(38, 10) AS o""",
    )
    found = run(admin, job(admin, SEND | {"to_table": "kinds"}))
    assert found["status"] == "done", found["error"]
    row = there.execute("SELECT *, b::text, j::text FROM kinds").fetchone()
    assert row[:1] + row[1:2] + row[3:8] == (
        5,
        True,
        0.1 + 0.2,
        Decimal("1.10"),
        dt.time(10, 11, 12, 500000),
        dt.datetime(2026, 1, 1, 0, 0, 0, 1),
        b"\x00\xffa",
    )
    assert str(row[8]) == "a0000000-0000-0000-0000-000000000001"
    assert row[11:] == ("ok", "ab  ", "abc", -5, Decimal("1234567890123456789012345678.0123456789")) + (
        "0.1",
        '{"b": 1.10}',
    )


def test_columns_must_match(admin, there):
    done(admin, "SELECT 1 AS id, 2 AS extra, 'x' AS made")
    error = fails(admin)
    for part in ("no column extra", "made is VARCHAR", "no column total, which", "no column note, which"):
        assert part in error
    assert "owner" not in error, "PostgreSQL has a value for it"
    assert "has no table public.nothing" in fails(admin, SEND | {"to_table": "nothing"})
    assert "no table called nothing" in fails(admin, SEND | {"from_table": "nothing"})


def test_empty_table(admin, there):
    done(admin, f"{ROWS} LIMIT 0")
    (step,) = run(admin, job(admin, SEND))["steps"]
    assert (step["status"], step["rows_sent"], orders(there)) == ("done", 0, [])


def test_policies_that_count_for_the_account(admin, there):
    """Then it would not see all rows, and would replace only some of them."""
    done(admin, ROWS)
    before = orders(there)
    there.execute("ALTER ROLE sender NOBYPASSRLS")
    try:
        assert "Give the account BYPASSRLS" in fails(admin)
        assert "Give the account BYPASSRLS" in fails(admin, UPDATE)
    finally:
        there.execute("ALTER ROLE sender BYPASSRLS")
    there.execute("REVOKE DELETE ON orders FROM sender")
    assert "lacks the permission DELETE on public.orders" in fails(admin)
    assert orders(there) == before


def test_rows_that_others_point_to(admin, there):
    there.execute(
        """CREATE TABLE lines (order_id bigint REFERENCES orders ON DELETE CASCADE);
           INSERT INTO lines VALUES (1)"""
    )
    done(admin, ROWS)
    assert "also delete or change rows in lines" in fails(admin)
    there.execute("DROP TABLE lines; CREATE TABLE lines (order_id bigint REFERENCES orders)")
    there.execute("INSERT INTO lines VALUES (1)")
    assert "update rows by a key instead" in fails(admin)
    assert run(admin, job(admin, UPDATE))["status"] == "done"
    assert there.execute("SELECT * FROM lines").fetchall() == [(1,)]


def test_only_the_listed_schemas(admin, there):
    there.execute("CREATE TABLE closed.t (id int); GRANT ALL ON closed.t TO sender")
    body = {"name": "x", "schedule": None, "zone": "UTC"}
    reply = admin.post("/api/jobs", json=body | {"steps": [SEND | {"to_schema": "closed", "to_table": "t"}]})
    assert (reply.status_code, "may not write in the schema closed" in reply.text) == (422, True)
    assert admin.get("/api/connections/app/targets").json() == [{"schema": "public", "name": "orders"}]
    reply = admin.get("/api/connections/app/target-columns?schema=closed&table=t")
    assert (reply.status_code, "may not write" in reply.text) == (422, True)
    columns = admin.get("/api/connections/app/target-columns?schema=public&table=orders").json()
    assert columns[0] == {"name": "id", "type": "bigint", "key": True}
    # What an admin takes away counts for the jobs that are there already.
    done(admin, ROWS)
    made = job(admin, SEND)
    settings = {key: OUT[key] for key in ("host", "port", "database", "username", "encryption")}
    reply = admin.put("/api/connections/app", json=settings | {"write_schemas": ["Final data"]})
    assert reply.json()["write_schemas"] == ["Final data"], reply.text
    assert "may not write in the schema public" in run(admin, made)["steps"][0]["error"]
    assert admin.put("/api/connections/app", json=settings).json()["write_schemas"] == ["Final data"]


def test_connections_that_read_stay_so(admin, there):
    reads = OUT | {"name": "reads", "write_schemas": None}
    assert admin.post("/api/connections", json=reads).json()["write_schemas"] is None
    settings = {key: OUT[key] for key in ("host", "port", "database", "username", "encryption")}
    reply = admin.put("/api/connections/reads", json=settings | {"write_schemas": ["public"]})
    assert (reply.status_code, "only reads" in reply.text) == (422, True)
    body = {"name": "x", "schedule": None, "zone": "UTC", "steps": [SEND | {"connection": "reads"}]}
    assert "reads only reads" in admin.post("/api/jobs", json=body).json()["detail"]
    # And the one that writes runs no SQL of people.
    for query in ("SELECT * FROM remote_query('app', 'SELECT 1')", "SELECT * FROM app.public.orders"):
        assert "only for sending tables" in sql(admin, query)["error"]
    assert admin.get("/api/connections/app/tables").status_code == 422
    for wrong in ([], ["pg_catalog"], ["information_schema"], ["nothing"]):
        assert (
            admin.post("/api/connections", json=OUT | {"name": "x", "write_schemas": wrong}).status_code
            == 422
        )
    assert admin.post("/api/connections", json=OUT | {"name": "x", "kind": "mysql"}).status_code == 422


def test_who_may_send(admin, there, person):
    done(admin, ROWS)
    ed = person("ed", "editor")
    body = {"name": "x", "schedule": None, "zone": "UTC", "steps": [SEND]}
    assert "This schema" in ed.post("/api/jobs", json=body).json()["detail"]
    admin.put("/api/schemas/sales/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert "no connection called app" in ed.post("/api/jobs", json=body).json()["detail"]
    admin.put("/api/connections/app/access", json={"everyone": "read", "people": []}).raise_for_status()
    made = job(ed, SEND)
    assert run(ed, made)["status"] == "done"
    admin.put("/api/connections/app/access", json={"everyone": None, "people": []}).raise_for_status()
    assert "no connection called app" in run(ed, made)["steps"][0]["error"]
    admin.delete("/api/connections/app").raise_for_status()
    assert "was deleted" in run(ed, made)["steps"][0]["error"]
    assert ed.get(f"/api/jobs/{made}").json()["steps"][0]["send"]["connection"] is None


def test_after_another_step(admin, there):
    first = item(admin, "Make", f"CREATE OR REPLACE TABLE sales.done AS {ROWS}")
    made = job(admin, first, SEND)
    assert [step["kind"] for step in admin.get(f"/api/jobs/{made}").json()["steps"]] == ["query", "send"]
    assert [step["status"] for step in run(admin, made)["steps"]] == ["done", "done"]
    sql(admin, "CREATE VIEW sales.few AS SELECT * FROM sales.done WHERE id = 4")
    assert run(admin, job(admin, SEND | {"from_table": "few"}))["steps"][0]["rows_sent"] == 1


def test_password_stays_secret(admin, there, caplog):
    caplog.set_level(logging.DEBUG)
    with app.state.pool.connection() as db:
        saved = bytes(db.execute("SELECT password FROM connections").fetchone()["password"])
    assert PASSWORD.encode() not in saved and app.state.vault.unlock(saved) == PASSWORD
    done(admin, ROWS)
    made = job(admin, SEND)
    assert run(admin, made)["status"] == "done"
    there.execute("ALTER ROLE sender NOLOGIN")
    try:
        failed = run(admin, made)
        assert "Can't connect to app" in failed["steps"][0]["error"]
    finally:
        there.execute("ALTER ROLE sender LOGIN")
    pages = [failed, admin.get("/api/connections").json(), admin.get(f"/api/jobs/{made}").json()]
    assert "writer-" not in caplog.text + str(pages)


def test_reading_is_still_read_only(admin, there):
    reads = CRM | {"name": "reads", "database": "send_test", "username": "sender", "password": PASSWORD}
    admin.post("/api/connections", json=reads).raise_for_status()
    before = orders(there)
    there.execute(
        """CREATE FUNCTION wipe() RETURNS int LANGUAGE plpgsql AS
           $$BEGIN DELETE FROM public.orders; RETURN 1; END$$"""
    )
    assert "read-only" in sql(admin, "SELECT * FROM remote_query('reads', 'SELECT wipe()')")["error"]
    assert orders(there) == before


# Supabase's own pooler and database


@pytest.mark.parametrize("port", [supabase.SESSION, supabase.TRANSACTION], ids=["session", "transaction"])
def test_through_the_pooler_of_supabase(admin, project, port):
    where = "host=127.0.0.1 port=59000 dbname=postgres user=postgres password=test-only"
    with psycopg.connect(where, autocommit=True) as con, app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
        db.commit()
        con.execute(
            """DROP TABLE IF EXISTS public.final;
               CREATE TABLE public.final (id bigint PRIMARY KEY, total numeric(10, 2));
               ALTER TABLE public.final ENABLE ROW LEVEL SECURITY;
               CREATE POLICY nobody ON public.final USING (false);
               INSERT INTO public.final VALUES (1, 1), (2, 2)"""
        )
        # As docs/connections.md says it. Not made anew each time, because the pooler keeps the old one.
        if not con.execute("SELECT 1 FROM pg_roles WHERE rolname = 'lakedojo_sender'").fetchone():
            con.execute("CREATE ROLE lakedojo_sender LOGIN PASSWORD 'test-only' BYPASSRLS")
        con.execute(
            """GRANT USAGE ON SCHEMA public TO lakedojo_sender;
               GRANT SELECT, INSERT, UPDATE, DELETE ON public.final TO lakedojo_sender"""
        )
        out = supabase.OWNER | {"name": "app", "port": port, "write_schemas": ["public"]}
        if port == supabase.SESSION:
            out["username"] = "lakedojo_sender.testproject"
        reply = admin.post("/api/connections", json=out | {"write_schemas": ["auth"]})
        assert "belongs to the database itself" in reply.text
        assert admin.post("/api/connections", json=out).status_code == 201
        make_schema(admin)
        done(admin, "SELECT range + 2 AS id, (range / 4)::DECIMAL(10, 2) AS total FROM range(45000)")
        for mode, count in (("update", 45001), ("replace", 45000)):
            found = run(admin, job(admin, (UPDATE | {"mode": mode}) | {"to_table": "final"}))
            assert found["status"] == "done", found["error"]
            assert con.execute("SELECT count(*) FROM public.final").fetchone() == (count,)
        con.execute("ALTER TABLE public.final ADD CHECK (id < 45000) NOT VALID")
        assert "check constraint" in fails(admin, SEND | {"to_table": "final"})
        assert con.execute("SELECT count(*) FROM public.final").fetchone() == (45000,)
        left = "SELECT count(*) FROM pg_class WHERE relname = 'lakedojo_rows'"
        assert con.execute(left).fetchone() == (0,)
        # test_supabase.py uses the same database.
        con.execute("DROP TABLE public.final")


def test_encryption(admin, there, tmp_path, monkeypatch):
    """With the certificate checked, as for Supabase's cloud, whatever the connection says."""
    authority, server = make_certificates(tmp_path)
    monkeypatch.setattr(remote_supabase, "CLOUD", ("localhost",))
    monkeypatch.setattr(remote_supabase, "CERTIFICATE", authority)
    done(admin, ROWS)
    with open_door(server, 55432) as port:
        out = OUT | {"name": "cloud", "kind": "supabase", "port": port}
        assert admin.post("/api/connections", json=out).status_code == 201
        found = run(admin, job(admin, SEND | {"connection": "cloud"}))
        assert (found["status"], len(orders(there))) == ("done", 3), found["error"]
        monkeypatch.undo()
        # Another authority than the one that signed it.
        monkeypatch.setattr(remote_supabase, "CLOUD", ("localhost",))
        assert "certificate verify failed" in fails(admin, SEND | {"connection": "cloud"})
        out = OUT | {"name": "plain", "port": port}
        assert admin.post("/api/connections", json=out).status_code == 422
        assert admin.post("/api/connections", json=out | {"encryption": "required"}).status_code == 201
        assert run(admin, job(admin, SEND | {"connection": "plain"}))["status"] == "done"


def test_kinds_without_a_writer():
    remote = Remote("x", "mysql", "h", 1, "d", "u", "p", "none")
    with pytest.raises(LakeError, match="only be used to read"):
        postgres_writer.open_writer(remote, ["public"])
