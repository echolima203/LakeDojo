"""Needs the server in sql_server.yml, and is skipped without it."""

import socket
import threading
import time
import uuid

import pytds
import pytest

from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run

HOST, PORT = "localhost", 51433
CRM = {
    "name": "erp",
    "kind": "sqlserver",
    "host": HOST,
    "port": PORT,
    "database": "Erp test]",
    "username": "reader",
    "password": "Hunter2-é' x;",
    "encryption": "required",
}


def running() -> bool:
    try:
        socket.create_connection((HOST, PORT), 1).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not running(), reason="tests/sql_server.yml is not running")


def as_owner(database: str = "master"):
    return pytds.connect(
        HOST, port=PORT, user="sa", password="Test-only-1", database=database, autocommit=True, timeout=60
    )


@pytest.fixture(scope="session")
def other_database():
    """A database of someone else, with an account that could also write in one table."""
    with as_owner() as con, con.cursor() as cursor:
        cursor.execute(
            """IF DB_ID('Erp test]') IS NOT NULL DROP DATABASE [Erp test]]];
               IF SUSER_ID('reader') IS NOT NULL DROP LOGIN reader;
               CREATE LOGIN reader WITH PASSWORD = N'Hunter2-é'' x;', CHECK_POLICY = OFF;"""
        )
        cursor.execute("CREATE DATABASE [Erp test]]]")
    with as_owner("Erp test]") as con, con.cursor() as cursor:
        for part in (
            "CREATE USER reader FOR LOGIN reader",
            """CREATE TABLE orders (id bigint, amount decimal(12, 2), big numeric(38, 0), price money,
                   ratio float, small real, paid bit, day date, made datetimeoffset, old datetime,
                   new datetime2(7), t time(7), note nvarchar(max), code uniqueidentifier, extra xml,
                   mixed sql_variant, raw varbinary(5), tiny tinyint, latin varchar(10))""",
            """INSERT INTO orders VALUES
                 (9007199254740993, 12.5, 99999999999999999999999999999999999999, 12.3456, 1.25, 1.1, 1,
                    '2026-01-31', '2026-01-31 10:00 +02:00', '2026-01-31 10:00',
                    '2026-01-31 10:00:01.1234567', '10:11', N'é "x" 日本',
                    '00000000-0000-0000-0000-00000000000a', '<a>1</a>', 5, 0x01, 255, 'é'),
                 (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL)""",
            "CREATE TABLE secret (x int)",
            "CREATE SEQUENCE numbers START WITH 1",
            "CREATE PROCEDURE clean AS DELETE FROM orders",
            "CREATE SCHEMA [Odd one]",
            'CREATE VIEW [Odd one].[My "new]] view] AS SELECT 1 AS [A b]',
            """GRANT SELECT, INSERT, UPDATE, DELETE, ALTER ON orders TO reader;
               GRANT CREATE TABLE TO reader;
               GRANT ALTER ON SCHEMA::dbo TO reader;
               GRANT UPDATE ON numbers TO reader;
               GRANT EXECUTE ON clean TO reader;
               GRANT SELECT ON [Odd one].[My "new]] view] TO reader""",
        ):
            cursor.execute(part)


@pytest.fixture
def erp(admin, other_database):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=CRM)
    assert reply.status_code == 201, reply.text
    return reply.json()


def test_only_working_connections_are_saved(admin, erp):
    def refused(**change) -> str:
        reply = admin.post("/api/connections", json=CRM | {"name": "other"} | change)
        assert reply.status_code == 422 and "Can't connect to other" in reply.text
        assert "Hunter2" not in reply.text and "None" not in reply.text
        return reply.json()["detail"]

    assert "refused" in refused(port=1)
    assert "Login failed" in refused(password="wrong")
    assert "Cannot open database" in refused(database="nothing")
    # The certificate of this server is one that it made itself.
    assert "certificate" in refused(encryption="verified")
    refused(host="server\\instance")
    # Something else answers there.
    refused(port=55432)


def test_line_is_encrypted(admin, erp):
    def encrypted() -> list:
        query = "SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id = @@SPID"
        return sql(admin, f"FROM remote_query('erp', '{query}')")

    with as_owner() as con, con.cursor() as cursor:
        cursor.execute("GRANT VIEW SERVER STATE TO reader")
    assert encrypted()["rows"] == [["TRUE"]]
    same = {key: CRM[key] for key in ("host", "port", "database", "username", "password")}
    assert admin.put("/api/connections/erp", json=same | {"encryption": "none"}).status_code == 200
    assert encrypted()["rows"] == [["FALSE"]]


def test_tables_and_preview(admin, erp):
    tables = admin.get("/api/connections/erp/tables").json()
    assert [(t["schema"], t["name"]) for t in tables] == [("dbo", "orders"), ("Odd one", 'My "new] view')]
    odd = {"schema": "Odd one", "table": 'My "new] view'}
    assert admin.get("/api/connections/erp/preview", params=odd).json() == {
        "columns": [{"name": "A b", "type": "whole number"}],
        "rows": [["1"]],
    }
    hidden = {"schema": "dbo", "table": "secret"}
    assert admin.get("/api/connections/erp/preview", params=hidden).status_code == 404
    assert "permission" in sql(admin, "FROM remote_query('erp', 'SELECT * FROM secret')")["error"]


def test_types(admin, erp):
    result = sql(admin, "SELECT * FROM remote_query('erp', 'SELECT * FROM orders ORDER BY id DESC;')")
    assert result["error"] is None
    assert [column["type"] for column in result["columns"]] == [
        "whole number", "decimal number", "decimal number", "decimal number", "decimal number",
        "decimal number", "yes/no", "date", "date and time", "date and time", "date and time", "text",
        "text", "text", "text", "text", "blob", "whole number", "text",
    ]  # fmt: skip
    assert result["rows"][0] == [
        "9007199254740993", "12.50", "9" * 38, "12.3456", "1.25", "1.1", "true", "2026-01-31",
        "2026-01-31 08:00:00+00", "2026-01-31 10:00:00", "2026-01-31 10:00:01.123456", "10:11:00",
        'é "x" 日本', "00000000-0000-0000-0000-00000000000a", "<a>1</a>", "5", "\\x01", "255", "é",
    ]  # fmt: skip
    assert result["rows"][1] == ["2"] + [None] * 18


def test_large_results_and_names(admin, erp):
    numbers = """SELECT TOP 40000 n, n + 1, n % 7 AS [N%s ]
        FROM (SELECT ROW_NUMBER() OVER (ORDER BY (SELECT 1)) n
              FROM sys.all_columns a CROSS JOIN sys.all_columns b) q ORDER BY n"""
    result = sql(
        admin,
        f"""WITH r AS (FROM remote_query('erp', '{numbers}'))
            SELECT count(*), sum(n), sum(column2), sum("N%s "),
                (SELECT count(*) FROM remote_query('erp', 'SELECT 1 AS x WHERE 1 = 0'))
            FROM r""",
    )
    assert result["error"] is None
    assert result["rows"] == [["40000", "800020000", "800060000", "119997", "0"]]


def test_never_writes(admin, erp):
    for query in (
        "DELETE FROM orders",
        "SELECT 1 AS a; DELETE FROM orders",
        "SELECT 1 AS a DELETE FROM orders",
        "SELECT 1 AS a; COMMIT; DELETE FROM orders",
        "COMMIT DELETE FROM orders SELECT 1 AS a",
        "INSERT INTO orders (id) OUTPUT inserted.id VALUES (9)",
        "WITH gone AS (SELECT * FROM orders) DELETE FROM gone OUTPUT deleted.id",
        "SELECT * INTO copied FROM orders",
        "EXEC clean",
        "clean",
        "/* SELECT */ EXEC clean",
        "EXEC (''DELETE FROM orders'')",
        "TRUNCATE TABLE orders",
        "CREATE TABLE more (x int)",
        "BEGIN SELECT 1 AS a END",
        "SELECT next /* x */ VALUE\nFOR numbers AS a",
        "'); DELETE FROM orders; --",
        "",
    ):
        result = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
        assert result["status"] == "failed", query
    assert sql(admin, "FROM remote_query('erp', 'SELECT COUNT(*) AS n FROM orders')")["rows"] == [["2"]]
    with as_owner("Erp test]") as con, con.cursor() as cursor:
        cursor.execute("SELECT name FROM sys.tables ORDER BY name")
        assert cursor.fetchall() == [("orders",), ("secret",)]
        cursor.execute("SELECT last_used_value FROM sys.sequences")
        assert cursor.fetchall() == [(None,)]


def test_copied_by_a_job(admin, erp):
    make_schema(admin)
    copy = """CREATE OR REPLACE TABLE sales.orders AS
        SELECT * FROM remote_query('erp', 'SELECT * FROM [dbo].[orders]')"""
    job_id = job(admin, item(admin, "Copy", copy))
    for _ in range(2):
        assert run(admin, job_id)["error"] is None
    table = admin.get("/api/schemas/sales/tables/orders").json()
    assert table["row_count"] == 2 and table["columns"][1]["type"] == "decimal number"


def test_stop(admin, erp):
    run_id, done = str(uuid.uuid4()), {}
    slow = """SELECT * FROM remote_query('erp', 'SELECT COUNT_BIG(*) AS n FROM sys.all_columns a
        CROSS JOIN sys.all_columns b CROSS JOIN sys.all_columns c')"""

    def running_there() -> int:
        with as_owner() as con, con.cursor() as cursor:
            cursor.execute(
                """SELECT COUNT(*) FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s
                       ON s.session_id = r.session_id WHERE s.program_name = 'LakeDojo'"""
            )
            return cursor.fetchall()[0][0]

    def work():
        done.update(admin.post("/api/runs", json={"id": run_id, "sql": slow}).json())

    thread = threading.Thread(target=work)
    started = time.monotonic()
    thread.start()
    time.sleep(1.5)
    assert running_there() == 1
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    thread.join(15)
    assert done["status"] == "stopped" and time.monotonic() - started < 10
    for _ in range(50):
        if not running_there():
            return
        time.sleep(0.1)
    raise AssertionError("The query still runs in SQL Server.")
