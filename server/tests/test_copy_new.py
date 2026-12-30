"""COPY INTO, which copies only what is new or changed in another database."""

import psycopg
import pytest

from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.statement import understand

from . import test_connections, test_databricks, test_mysql, test_sql_server
from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run

crm, other_database = test_connections.crm, test_connections.other_database
dbx, workspace = test_databricks.dbx, test_databricks.workspace


def copy(client, query: str, by: str = "changed", key: str = "id", name: str = "crm") -> dict:
    query = query.replace("'", "''")
    return sql(
        client,
        f"COPY INTO sales.copied\nFROM remote_query('{name}', '{query}')\nNEW ROWS BY {by}\nKEY {key};",
    )


def rows(client, columns: str = "id, note") -> list[list]:
    return sql(client, f"SELECT {columns} FROM sales.copied ORDER BY 1, 2")["rows"]


def follow(admin, write, table: str, name: str, column: str = "changed", latest: int = 3) -> None:
    """The same steps in every kind of database. It starts with the rows 1 to 3."""
    query = f"SELECT * FROM {table}"
    make_schema(admin)

    def again() -> dict:
        return copy(admin, query, column, name=name)

    first = again()
    assert (first["status"], first["row_count"], first["kind"]) == ("done", 3, "copy"), first["error"]
    before = app.state.lake.version("sales", "copied")
    # Nothing new, so the table doesn't get another version.
    assert again()["row_count"] == 0
    assert app.state.lake.version("sales", "copied") == before
    write(f"UPDATE {table} SET note = 'other' WHERE id = {latest}")
    assert again()["row_count"] == 1, "a change in the same moment is seen too"
    write(f"DELETE FROM {table} WHERE id = 1")
    write(f"INSERT INTO {table} SELECT 4, {column}, 'new' FROM {table} WHERE id = {latest}")
    write(f"INSERT INTO {table} VALUES (5, NULL, 'no time')")
    found = again()
    assert (found["status"], found["row_count"]) == ("done", 2), found["error"]
    assert rows(admin) == [["1", "a"], ["2", "b"], ["3", "other"], ["4", "new"], ["5", "no time"]]


@pytest.mark.parametrize(
    ("kind", "values"),
    [
        ("timestamptz", ["2026-01-01 10:00+02", "2026-01-02 10:00+02", "2026-01-03 10:00:00.123456+02"]),
        ("timestamp", ["2026-01-01 10:00", "2026-01-02 10:00", "2026-01-03 10:00:00.123456"]),
        ("date", ["2026-01-01", "2026-01-02", "2026-01-03"]),
        ("bigint", ["9007199254740991", "9007199254740992", "9007199254740993"]),
        ("numeric(10, 3)", ["-3.5", "1.001", "1.002"]),
        ("double precision", ["1e-7", "0.1", "1e22"]),
    ],
)
def test_postgresql(admin, crm, kind, values):
    with psycopg.connect("host=localhost port=55432 user=lakedojo dbname=crm_test", autocommit=True) as con:
        con.execute(
            f"""DROP TABLE IF EXISTS follow; CREATE TABLE follow (id int, "Changed" {kind}, note text);
                GRANT SELECT ON follow TO reader;"""
        )
        for number, value in enumerate(values, 1):
            con.execute("INSERT INTO follow VALUES (%s, %s, %s)", [number, value, " abc"[number]])
        follow(admin, con.execute, "follow", "crm", '"Changed"')


@pytest.mark.parametrize("kind", ["datetime", "datetime(6)", "timestamp(6)", "date", "bigint unsigned"])
@pytest.mark.parametrize("server", test_mysql.PORTS)
def test_mysql_and_mariadb(admin, server, kind):
    try:
        con = test_mysql.as_owner(test_mysql.PORTS[server])
    except test_mysql.pymysql.Error:
        pytest.skip("tests/mysql.yml is not running")
    with con, con.cursor() as cursor:
        cursor.execute("CREATE DATABASE IF NOT EXISTS follow")
        cursor.execute("SET time_zone = '+05:00'")
        cursor.execute("DROP TABLE IF EXISTS follow.rows_here")
        cursor.execute(f"CREATE TABLE follow.rows_here (id int, changed {kind} NULL, note text)")
        for number in (1, 2, 3):
            value = str(number) if "int" in kind else f"2026-01-0{number} 10:00:00"
            cursor.execute(
                "INSERT INTO follow.rows_here VALUES (%s, %s, %s)", (number, value, " abc"[number])
            )
        settings = test_mysql.SHOP | {"port": test_mysql.PORTS[server], "database": "follow"}
        with app.state.pool.connection() as db:
            db.execute("TRUNCATE connections CASCADE")
        reply = admin.post(
            "/api/connections", json=settings | {"username": "root", "password": "Test-only-1"}
        )
        assert reply.status_code == 201, reply.text
        follow(admin, cursor.execute, "follow.rows_here", "shop")


@pytest.mark.skipif(not test_sql_server.running(), reason="tests/sql_server.yml is not running")
@pytest.mark.parametrize("kind", ["datetime", "datetime2(7)", "datetimeoffset", "date", "int", "money"])
def test_sql_server_kinds(admin, kind):
    with test_sql_server.as_owner() as con, con.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS follow")
        cursor.execute(
            f"CREATE TABLE follow (id int NOT NULL, changed {kind}, note varchar(20), PRIMARY KEY (id))"
        )
        for number in (1, 2, 3):
            value = str(number) if kind in ("int", "money") else f"2026-01-0{number} 10:00:00.123"
            value = value[:10] if kind == "date" else value
            cursor.execute(f"INSERT INTO follow VALUES ({number}, '{value}', '{' abc'[number]}')")
        with app.state.pool.connection() as db:
            db.execute("TRUNCATE connections CASCADE")
        settings = test_sql_server.CRM | {
            "name": "erp",
            "database": "master",
            "username": "sa",
            "password": "Test-only-1",
        }
        reply = admin.post("/api/connections", json=settings)
        assert reply.status_code == 201, reply.text
        shown = admin.get("/api/connections/erp/columns?schema=dbo&table=follow").json()
        assert [(c["name"], c["key"]) for c in shown] == [("id", True), ("changed", False), ("note", False)]
        assert shown[1]["kind"] == ("number" if kind in ("int", "money") else "time")
        follow(admin, cursor.execute, "follow", "erp")


@pytest.mark.parametrize("kind", ["timestamptz", "timestamp"])
def test_databricks_kinds(admin, dbx, kind):
    dbx.db.execute(f"""CREATE TABLE sales.follow AS
        SELECT id, ('2026-01-0' || id || ' 10:00')::{kind} AS changed,
        note FROM (VALUES (1, 'a'), (2, 'b'), (3, 'c')) v(id, note)""")
    follow(admin, dbx.db.execute, "sales.follow", "dbx")
    asked = len([1 for _, path in dbx.asked if path == "/api/2.0/sql/statements"])
    shown = admin.get("/api/connections/dbx/columns?schema=sales&table=orders").json()
    assert [(one["name"], one["type"], one["kind"], one["key"]) for one in shown] == [
        ("id", shown[0]["type"], "number", True),
        ("changed", shown[1]["type"], "time", False),
        ("tags", shown[2]["type"], "other", False),
    ]
    assert asked == len([1 for _, path in dbx.asked if path == "/api/2.0/sql/statements"])


@pytest.fixture
def source(admin, crm):
    make_schema(admin)
    with psycopg.connect("host=localhost port=55432 user=lakedojo dbname=crm_test", autocommit=True) as con:
        con.execute(
            """DROP TABLE IF EXISTS follow CASCADE;
               CREATE TABLE follow (id int, part text, changed timestamptz, note text,
                   PRIMARY KEY (part, id));
               INSERT INTO follow VALUES (1, 'x', now(), 'a'), (1, 'y', now(), 'b');
               GRANT SELECT ON follow TO reader;"""
        )
        yield con


def test_only_new_rows_are_asked_for(admin, source):
    """Old rows stay as they are, also when they change without a new time."""
    query = "SELECT * FROM follow"
    source.execute("UPDATE follow SET changed = now() - INTERVAL '1 day' WHERE part = 'x'")
    assert copy(admin, query, key="(id, part)")["row_count"] == 2
    source.execute("UPDATE follow SET note = 'unseen' WHERE part = 'x'")
    assert copy(admin, query, key="(id, part)")["row_count"] == 0
    # It was saved a little later than its time says.
    source.execute("INSERT INTO follow VALUES (2, 'x', now() - INTERVAL '5 minutes', 'late')")
    assert copy(admin, query, key="(id, part)")["row_count"] == 1
    # A mistake far in the future doesn't stop the copies.
    source.execute("INSERT INTO follow VALUES (3, 'x', '9000-01-01', 'mistake')")
    assert copy(admin, query, key="(id, part)")["row_count"] == 1
    source.execute("INSERT INTO follow VALUES (4, 'x', now() + INTERVAL '2 days', 'after')")
    assert copy(admin, query, key="(id, part)")["row_count"] == 1
    assert len(rows(admin)) == 5
    shown = admin.get("/api/connections/crm/columns?schema=public&table=follow").json()
    assert [(c["name"], c["kind"], c["key"]) for c in shown] == [
        ("id", "number", True),
        ("part", "other", True),
        ("changed", "time", False),
        ("note", "other", False),
    ]


@pytest.mark.parametrize(
    ("query", "by", "key", "problem"),
    [
        ("SELECT * FROM follow", "changed", "id", "Several rows have the same id"),
        ("SELECT 1 AS id, now() AS changed, NULL AS x", "changed", "x", "x is empty in some rows"),
        ("SELECT * FROM follow", "nope", "(id, part)", "gives no column nope"),
        ("SELECT * FROM follow", "changed", "nope", "gives no column nope"),
        ("DELETE FROM orders RETURNING id", "id", "id", "crm:"),
    ],
)
def test_what_goes_wrong(admin, source, query, by, key, problem):
    reply = copy(admin, query, by, key)
    assert reply["status"] == "failed" and problem in reply["error"]
    assert "copied" not in app.state.lake.tables("sales")


def test_what_goes_wrong_later(admin, source):
    assert copy(admin, "SELECT * FROM follow", key="(id, part)")["status"] == "done"
    for query, by, problem in (
        ("SELECT * FROM follow", "note", "needs a column with a time or a number"),
        ("SELECT *, 1 AS more FROM follow", "changed", "no longer the same"),
        ("SELECT 1) AS x; DELETE FROM orders; SELECT * FROM (SELECT * FROM follow", "changed", "crm:"),
    ):
        reply = copy(admin, query, by, "(id, part)")
        assert reply["status"] == "failed" and problem in reply["error"], reply
    assert rows(admin) == [["1", "a"], ["1", "b"]]
    assert source.execute("SELECT count(*) FROM orders").fetchone()[0] == 2


def test_who_may_copy(admin, source, person):
    editor = person("ed", "editor")
    assert "no" in copy(editor, "SELECT * FROM follow")["error"].lower()
    assert "copied" not in app.state.lake.tables("sales")


def test_in_a_job_with_its_own_limit(admin, source, monkeypatch):
    text = """-- every night
        copy into sales.copied from remote_query('crm', 'SELECT f.*, pg_sleep(0.5)::text FROM follow f')
        new rows by "changed" key (part, id)"""
    query = item(admin, "Copy", text)
    monkeypatch.setattr(app.state.runner, "minutes", 0.5 / 60)
    assert run(admin, job(admin, query))["error"] is None
    stopped = sql(admin, text)
    assert stopped["status"] == "failed" and "A job can run longer." in stopped["error"]
    monkeypatch.setattr(app.state.runner, "job_minutes", 0.5 / 60)
    assert "ran longer than" in run(admin, job(admin, query))["error"]


@pytest.mark.parametrize(
    "wrong",
    [
        "COPY INTO sales.x FROM remote_query('crm', 'SELECT 1')",
        "COPY INTO sales.x FROM remote_query('crm', 'SELECT 1') WHERE a = 1 NEW ROWS BY a KEY b",
        "COPY INTO sales.x FROM sales.y NEW ROWS BY a KEY b",
        "COPY INTO sales.x FROM remote_query('crm', 'a') NEW ROWS BY a KEY ()",
        "COPY INTO sales.x FROM remote_query('crm', 'a') NEW ROWS BY a KEY b; DROP TABLE sales.y",
        "COPY INTO sales.x FROM remote_query('crm', 'a' || 'b') NEW ROWS BY a KEY b",
    ],
)
def test_other_forms(wrong):
    with pytest.raises(LakeError, match="COPY INTO needs|Only one statement"):
        understand(wrong)


def test_the_form():
    found = understand(
        """COPY INTO "Sales".x FROM remote_query( 'crm' , 'it''s') NEW ROWS BY "Last Change" KEY (a, "b c")"""
    )
    assert found.target == ("sales", "x") and found.remote == {("crm", "it's")}
    assert (found.new_by, found.key) == ("Last Change", ["a", "b c"])
