"""Needs the server in db2.yml, and is skipped without it."""

import socket
import threading
import time
import uuid

import pytest

from lakedojo.db2_line import SQLSTT, Db2Error, Line
from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run
from .test_oracle import behind_tls

HOST, PORT = "localhost", 50000
CRM = {
    "name": "erp",
    "kind": "db2",
    "host": HOST,
    "port": PORT,
    "database": "testdb",
    "username": "reader",
    "password": "Reader-only-1",
    "encryption": "none",
}


def running() -> bool:
    try:
        socket.create_connection((HOST, PORT), 1).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not running(), reason="tests/db2.yml is not running")


class Owner(Line):
    """LakeDojo's own line can't change anything, so this adds the two commands for that."""

    def do(self, *statements: str) -> None:
        for one in statements:
            text = one.encode()
            whole = b"\x00" + len(text).to_bytes(4, "big") + text + b"\xff"
            self._send((0x200A, self.package), (SQLSTT, whole))
            self._answer()
        self._send((0x200E, b""))
        self._answer()

    def get(self, query: str) -> list[tuple]:
        return [row for part in self.query(query)[1] for row in part]


@pytest.fixture(scope="session")
def owner():
    line = Owner(socket.create_connection((HOST, PORT)), 600)
    line.sign_in("testdb", "db2inst1", "Test-only-1")
    yield line
    line.close()


MANY = [f"column_{number}" for number in range(200)]


@pytest.fixture(scope="session")
def other_database(owner):
    """A database of someone else, with an account that could also write in one table."""
    for gone in (
        "DROP TABLE shop.orders", "DROP TABLE shop.secret", "DROP TABLE shop.wide", "DROP TABLE shop.long",
        "DROP SEQUENCE shop.numbers", 'DROP VIEW "Odd one"."My ""new"" view"', "DROP TABLE reader.own",
    ):  # fmt: skip
        try:
            owner.do(gone)
        except Db2Error as error:
            assert error.code == -204
    owner.do(
        """CREATE TABLE shop.orders (id BIGINT NOT NULL PRIMARY KEY, amount DECIMAL(12, 2),
               big DECIMAL(31, 0), price DECFLOAT(34), ratio DOUBLE, small REAL, tiny SMALLINT, paid BOOLEAN,
               day DATE, at TIME, made TIMESTAMP(12), note VARCHAR(50), long_note CLOB(1M), code CHAR(3),
               wide_code GRAPHIC(3), wide_note VARGRAPHIC(20), raw_one BINARY(1), raw_two VARBINARY(5),
               raw_three BLOB(1M), raw_four VARCHAR(5) FOR BIT DATA)""",
        """INSERT INTO shop.orders VALUES (9007199254740993, -12.5,
               9999999999999999999999999999999, 8.9e100, 1.25, 1.1, -3, TRUE, '2026-01-31', '24:00:00',
               '2026-01-31-10.00.01.123456789012', 'é "x" 日', 'long é', 'a', '日',
               '日本', BX'01', BX'0203', BLOB(BX'0405'), x'06')""",
        "INSERT INTO shop.orders (id, long_note, note) VALUES (2, '', '')",
        "CREATE TABLE shop.secret (x INT)",
        f"CREATE TABLE shop.wide ({', '.join(f'{name} INT' for name in MANY)})",
        f"INSERT INTO shop.wide VALUES ({', '.join(map(str, range(200)))})",
        "CREATE TABLE shop.long (id INT, text CLOB(1M), other CLOB(1M), last VARCHAR(20000))",
        """INSERT INTO shop.long WITH n (i) AS (VALUES 1 UNION ALL SELECT i + 1 FROM n WHERE i < 60)
               SELECT i, REPEAT(CLOB('abcé'), MOD(i, 5) * 20000),
                   CASE MOD(i, 3) WHEN 0 THEN NULL ELSE 'x' END,
                   VARCHAR(REPEAT(CLOB('z'), i * 300)) FROM n""",
        "CREATE SEQUENCE shop.numbers",
        'CREATE VIEW "Odd one"."My ""new"" view" AS SELECT 1 AS "A b" FROM sysibm.sysdummy1',
        "CREATE TABLE reader.own (x INT)",
        "GRANT SELECT, INSERT, UPDATE, DELETE, ALTER ON shop.orders TO USER reader",
        "GRANT SELECT ON shop.wide TO USER reader",
        "GRANT SELECT ON shop.long TO PUBLIC",
        "GRANT CONNECT, CREATETAB ON DATABASE TO USER reader",
        'GRANT SELECT ON "Odd one"."My ""new"" view" TO USER reader',
        "GRANT USAGE ON SEQUENCE shop.numbers TO USER reader",
    )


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
        assert "Reader-only" not in reply.text and "None" not in reply.text
        return reply.json()["detail"]

    assert "refused" in refused(port=1)
    assert "encryption" not in refused(port=1, encryption="required")
    assert "password is wrong" in refused(password="wrong")
    assert "Western letters" in refused(password="日")
    assert "no such database" in refused(database="nothing")
    assert "no encryption on this port" in refused(encryption="required")
    # Something else answers there.
    refused(port=55432)


def test_tables_and_preview(admin, erp):
    tables = admin.get("/api/connections/erp/tables").json()
    assert [(t["schema"], t["name"], t["view"]) for t in tables] == [
        ("Odd one", 'My "new" view', True),
        ("SHOP", "LONG", False),
        ("SHOP", "ORDERS", False),
        ("SHOP", "WIDE", False),
    ]
    odd = {"schema": "Odd one", "table": 'My "new" view'}
    assert admin.get("/api/connections/erp/preview", params=odd).json() == {
        "columns": [{"name": "A b", "type": "whole number"}],
        "rows": [["1"]],
    }
    hidden = {"schema": "SHOP", "table": "SECRET"}
    assert admin.get("/api/connections/erp/preview", params=hidden).status_code == 404
    refused = sql(admin, "FROM remote_query('erp', 'SELECT * FROM shop.secret')")["error"]
    assert "does not have the required authorization or privilege" in refused


def test_types(admin, erp):
    query = "SELECT * FROM shop.orders ORDER BY id DESC;"
    result = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
    assert result["error"] is None
    assert [column["type"] for column in result["columns"]] == [
        "whole number", "decimal number", "decimal number", "decimal number", "decimal number",
        "decimal number", "whole number", "yes/no", "date", "text", "date and time", "text", "text", "text",
        "text", "text", "blob", "blob", "blob", "blob",
    ]  # fmt: skip
    assert result["rows"][0] == [
        "9007199254740993", "-12.50", "9" * 31, "8.9e+100", "1.25", "1.1", "-3", "true", "2026-01-31",
        "24:00:00", "2026-01-31 10:00:01.123456", 'é "x" 日', "long é", "a  ", "日  ", "日本",
        "\\x01", "\\x02\\x03", "\\x04\\x05", "\\x06",
    ]  # fmt: skip
    assert result["rows"][1] == ["2"] + [None] * 10 + ["", ""] + [None] * 7


def test_wide_and_long_rows(admin, erp):
    wide = sql(admin, "SELECT * FROM remote_query('erp', 'SELECT * FROM shop.wide')")
    assert [one["name"] for one in wide["columns"]] == [name.upper() for name in MANY]
    assert wide["rows"] == [[str(number) for number in range(200)]]
    long = sql(
        admin,
        """SELECT id, length(text), right(text, 4), other, length(last) FROM erp.shop.long ORDER BY id""",
    )
    assert long["error"] is None
    assert long["rows"] == [
        [str(i), str(i % 5 * 80000), "abcé" if i % 5 else "", "x" if i % 3 else None, str(i * 300)]
        for i in range(1, 61)
    ]


def test_as_a_table(admin, erp):
    columns = admin.get("/api/connections/erp/columns", params={"schema": "SHOP", "table": "ORDERS"})
    kinds = {one["name"]: (one["type"], one["kind"], one["key"]) for one in columns.json()}
    assert kinds["ID"] == ("bigint", "number", True)
    assert kinds["DAY"] == ("date", "time", False)
    assert kinds["RAW_FOUR"] == ("varbinary", "other", False)
    for where, rows in (
        ("id = 2", 1),
        ("id > 2 AND amount <= -12.5", 1),
        ("note = 'é \"x\" 日'", 1),
        ("note IN ('', 'b')", 1),
        ("code = 'a  '", 1),
        ("day = '2026-01-31'", 1),
        ("day > '2026-01-31'", 0),
        ("made >= '2026-01-31 10:00:01.123456'", 1),
        ("made = '2026-01-31 10:00:01.123456'", 1),
        ("made < '2026-01-31'", 0),
        ("wide_note = '日本'", 1),
        ("long_note = 'long é'", 1),
        ("paid", 1),
    ):
        result = sql(admin, f"SELECT id, note FROM erp.shop.orders WHERE {where}")
        assert result["error"] is None and len(result["rows"]) == rows, (where, result["error"])
    assert sql(admin, "SELECT count(*) FROM erp.shop.orders")["rows"] == [["2"]]
    assert len(sql(admin, "SELECT * FROM erp.shop.orders LIMIT 1")["rows"]) == 1


def test_large_results(admin, erp):
    numbers = """WITH n (i) AS (VALUES 1 UNION ALL SELECT i + 1 FROM n WHERE i < 40000)
        SELECT i AS n, i * 2 AS m, RPAD(CHAR(i), 40, ''x'') AS text FROM n"""
    result = sql(
        admin,
        f"""SELECT count(*), sum(n), sum(m), count(DISTINCT text), min(length(text)),
                (SELECT count(*) FROM remote_query('erp', 'SELECT 1 AS x FROM shop.orders WHERE 1 = 0'))
            FROM remote_query('erp', '{numbers}')""",
    )
    assert result["error"] is None
    assert result["rows"] == [["40000", "800020000", "1600040000", "40000", "40", "0"]]


def test_an_error_in_the_middle(admin, erp):
    broken = """WITH n (i) AS (VALUES 1 UNION ALL SELECT i + 1 FROM n WHERE i < 9000)
        SELECT 10 / (i - 8000) AS x FROM n"""
    result = sql(admin, f"SELECT count(*) FROM remote_query('erp', '{broken}')")
    assert "Division by zero" in result["error"]


def test_never_writes(admin, erp, owner):
    for query in (
        "DELETE FROM shop.orders",
        "SELECT 1 AS a FROM shop.orders; DELETE FROM shop.orders",
        "BEGIN DELETE FROM shop.orders; COMMIT; END",
        "TRUNCATE TABLE shop.orders IMMEDIATE",
        "CREATE TABLE reader.more (x INT)",
        "INSERT INTO shop.orders (id) VALUES (9)",
        "COMMIT",
        "SET SCHEMA shop",
        "VALUES NEXT /* x */ VALUE FOR shop.numbers",
        "VALUES shop.numbers.NEXTVAL",
        "",
    ):
        result = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
        assert result["status"] == "failed", query
    # These are a SELECT for Db2, and are undone right after it.
    for query in (
        "SELECT id FROM OLD TABLE (DELETE FROM shop.orders)",
        "SELECT id FROM FINAL TABLE (INSERT INTO shop.orders (id) VALUES (9))",
    ):
        sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
    count = "FROM remote_query('erp', 'SELECT COUNT(*) AS n FROM shop.orders')"
    assert sql(admin, count)["rows"] == [["2"]]
    assert owner.get("SELECT COUNT(*) FROM syscat.tables WHERE tabschema = 'READER'") == [(1,)]


def test_copied_by_a_job(admin, erp):
    make_schema(admin)
    copy = """COPY INTO sales.orders
        FROM remote_query('erp', 'SELECT * FROM shop.orders')
        NEW ROWS BY {} KEY id"""
    for column in ("day", "made", "id"):
        admin.delete("/api/schemas/sales/tables/orders")
        job_id = job(admin, item(admin, f"Copy {column}", copy.format(column)))
        for _ in range(2):
            assert run(admin, job_id)["error"] is None, column
        table = admin.get("/api/schemas/sales/tables/orders").json()
        assert table["row_count"] == 2 and table["columns"][1]["type"] == "decimal number"


def test_encryption(admin, erp, tmp_path):
    with behind_tls(tmp_path, HOST, PORT) as port:
        secure = CRM | {"name": "secure", "host": "127.0.0.1", "port": port, "encryption": "required"}
        assert admin.post("/api/connections", json=secure).status_code == 201
        assert sql(admin, "SELECT count(*) FROM secure.shop.orders")["rows"] == [["2"]]
        refused = admin.post("/api/connections", json=secure | {"name": "other", "encryption": "verified"})
        assert refused.status_code == 422 and "certificate" in refused.json()["detail"].lower()


def test_stop(admin, erp, owner):
    run_id, done = str(uuid.uuid4()), {}
    slow = """SELECT * FROM remote_query('erp', 'SELECT COUNT_BIG(*) AS n FROM syscat.columns a
        CROSS JOIN syscat.columns b CROSS JOIN syscat.columns c')"""

    def running_there() -> int:
        return owner.get(
            """SELECT COUNT(*) FROM TABLE(MON_GET_CONNECTION(NULL, -1)) c
               JOIN TABLE(MON_GET_ACTIVITY(NULL, -1)) a ON a.application_handle = c.application_handle
               WHERE c.session_auth_id = 'READER'"""
        )[0][0]

    def work():
        done.update(admin.post("/api/runs", json={"id": run_id, "sql": slow}).json())

    thread = threading.Thread(target=work)
    started = time.monotonic()
    thread.start()
    time.sleep(2)
    assert running_there() == 1
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    thread.join(15)
    assert done["status"] == "stopped" and time.monotonic() - started < 10
    for _ in range(50):
        if not running_there():
            return
        time.sleep(0.1)
    raise AssertionError("The query still runs in Db2.")
