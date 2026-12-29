"""Needs the server in hana.yml, and is skipped without it."""

import socket
import threading
import time
import uuid

import pyarrow as pa
import pyhdb_rs
import pytest

from lakedojo.main import app

from .test_catalog import make_schema
from .test_connected_tables import ROWS, same_answers
from .test_connections import sql
from .test_jobs import item, job, run
from .test_oracle import behind_tls

HOST, PORT = "localhost", 39041
ERP = {
    "name": "erp",
    "kind": "hana",
    "host": HOST,
    "port": PORT,
    "database": "",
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


pytestmark = pytest.mark.skipif(not running(), reason="tests/hana.yml is not running")


class Owner:
    def __init__(self) -> None:
        builder = pyhdb_rs.ConnectionBuilder().host(HOST).port(PORT)
        self.con = builder.credentials("SYSTEM", "Test-only-1").build()

    def do(self, *statements: str) -> None:
        for one in statements:
            self.con.cursor().execute(one)

    def get(self, query: str) -> list[dict]:
        return pa.RecordBatchReader.from_stream(self.con.execute_arrow(query)).read_all().to_pylist()


# What HANA Studio makes of a calculation view with a total.
SCENARIO = """<?xml version="1.0"?>
<cubeSchema version="2" operation="createCalculationScenario" defaultLanguage="$$language$$">
<calculationScenario schema="SHOP" name="SALES_SCENARIO">
<dataSources><tableDataSource name="sales" schema="SHOP" table="SALES">
<attributes><allAttribute/></attributes></tableDataSource></dataSources>
<calculationViews><aggregation name="total" defaultViewFlag="true"><inputs><input name="sales"/></inputs>
<viewAttributes><viewAttribute name="REGION"/><viewAttribute name="YEAR"/></viewAttributes>
<keyfigures><keyfigure name="AMOUNT" aggregationType="sum"/></keyfigures></aggregation></calculationViews>
</calculationScenario></cubeSchema>"""


@pytest.fixture(scope="session")
def owner():
    return Owner()


@pytest.fixture(scope="session")
def other_database(owner):
    """An SAP system of someone else, with an account that could also write in one table."""
    for gone in (
        'DROP VIEW "_SYS_BIC"."sales/CV_SALES"', "DROP SCHEMA shop CASCADE", "DROP SCHEMA hidden CASCADE",
        "DROP USER reader CASCADE",
    ):  # fmt: skip
        try:
            owner.do(gone)
        except pyhdb_rs.Error as error:
            assert "invalid" in str(error), error
    owner.do(
        'CREATE USER reader PASSWORD "Reader-only-1" NO FORCE_FIRST_PASSWORD_CHANGE',
        "CREATE SCHEMA shop",
        "CREATE SCHEMA hidden",
        """CREATE COLUMN TABLE shop.orders (id BIGINT PRIMARY KEY, amount DECIMAL(15, 2),
               big DECIMAL(38, 0), price DECIMAL, small SMALLDECIMAL, ratio DOUBLE, half REAL, tiny TINYINT,
               paid BOOLEAN, day DATE, at TIME, made TIMESTAMP, made_second SECONDDATE,
               note NVARCHAR(50), erdat NVARCHAR(8), matnr ALPHANUM(6), long_note NCLOB, raw VARBINARY(5),
               file BLOB)""",
        f"""INSERT INTO shop.orders VALUES (9007199254740993, -12.5, {"9" * 38}, 8.9e100, 1.25, 1.1, 1.5,
               200, TRUE, '2026-01-31', '23:59:59', '2026-01-31 10:00:01.1234567', '9999-12-31 23:59:59',
               'é "x" 日', '20260131', '12', 'long é', x'01', x'0203')""",
        """INSERT INTO shop.orders (id, note, erdat, made) VALUES (2, '', '00000000',
               '0001-01-01 00:00:00')""",
        "CREATE COLUMN TABLE hidden.secret (x INT)",
        'CREATE COLUMN TABLE shop."/BIC/AZSALES00" ("/BIC/ZQTY" DECIMAL(17, 3), doc NVARCHAR(10))',
        """INSERT INTO shop."/BIC/AZSALES00" VALUES (1.5, '1')""",
        'CREATE VIEW shop."My ""new"" view" AS SELECT 1 AS "A b" FROM dummy',
        "CREATE VIEW shop.one_day (IN p_day NVARCHAR(8)) AS SELECT id FROM shop.orders WHERE erdat = :p_day",
        "CREATE COLUMN TABLE shop.lists (id INT, numbers INT ARRAY)",
        "INSERT INTO shop.lists VALUES (1, ARRAY(1, 2))",
        """CREATE COLUMN TABLE shop.sales (id INT, region NVARCHAR(10), year NVARCHAR(4),
               amount DECIMAL(15, 2))""",
        "INSERT INTO shop.sales VALUES (1, 'EU', '2025', 10.5)",
        "INSERT INTO shop.sales VALUES (2, 'EU', '2026', 20)",
        "INSERT INTO shop.sales VALUES (3, 'EU', '2026', 1)",
        "INSERT INTO shop.sales VALUES (4, 'US', '2026', 5)",
        "CREATE SEQUENCE shop.numbers",
        f"CREATE CALCULATION SCENARIO shop.sales_scenario USING '{SCENARIO}'",
        """CREATE COLUMN VIEW "_SYS_BIC"."sales/CV_SALES" WITH PARAMETERS (indexType=11,
               'PARENTCALCINDEXSCHEMA'='SHOP', 'PARENTCALCINDEX'='SALES_SCENARIO',
               'PARENTCALCNODE'='total')""",
        "GRANT SELECT, INSERT, DELETE ON SCHEMA shop TO reader",
        'GRANT SELECT ON "_SYS_BIC"."sales/CV_SALES" TO reader',
    )


@pytest.fixture
def erp(admin, other_database):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=ERP)
    assert reply.status_code == 201, reply.text
    return reply.json()


def test_only_working_connections_are_saved(admin, erp):
    def refused(**change) -> str:
        reply = admin.post("/api/connections", json=ERP | {"name": "other"} | change)
        assert reply.status_code == 422 and "Reader-only" not in reply.text
        return reply.json()["detail"]

    assert "refused" in refused(port=1)
    assert "password is wrong" in refused(password="wrong")
    assert 'no database "nothing"' in refused(database="nothing", port=39017)
    assert "Enter the name of the database" in refused(kind="postgresql")
    # Something else answers there.
    assert "not SAP HANA" in refused(port=55432, encryption="none")
    # The port of the whole system finds the tenant by its name.
    tenant = ERP | {"name": "tenant", "port": 39017, "database": "HXE"}
    assert admin.post("/api/connections", json=tenant).status_code == 201


def test_tables_and_preview(admin, erp):
    tables = admin.get("/api/connections/erp/tables").json()
    assert [(t["schema"], t["name"], t["view"]) for t in tables] == [
        ("SHOP", "/BIC/AZSALES00", False),
        ("SHOP", "LISTS", False),
        ("SHOP", 'My "new" view', True),
        ("SHOP", "ONE_DAY", True),
        ("SHOP", "ORDERS", False),
        ("SHOP", "SALES", False),
        ("_SYS_BIC", "sales/CV_SALES", True),
    ]

    def preview(name: str, schema: str = "SHOP"):
        return admin.get("/api/connections/erp/preview", params={"schema": schema, "table": name})

    assert preview('My "new" view').json() == {
        "columns": [{"name": "A b", "type": "whole number"}],
        "rows": [["1"]],
    }
    assert preview("/BIC/AZSALES00").json()["rows"] == [["1.500", "1"]]
    assert "Leave this column out" in preview("LISTS").text
    assert "without input arguments" in preview("ONE_DAY").text
    assert preview("SECRET", "HIDDEN").status_code == 404
    refused = sql(admin, "FROM remote_query('erp', 'SELECT * FROM hidden.secret')")["error"]
    assert "insufficient privilege" in refused and "SQLSTATE" not in refused


def test_types(admin, erp):
    result = sql(admin, "FROM remote_query('erp', 'SELECT * FROM shop.orders ORDER BY id DESC;')")
    assert result["error"] is None
    assert [column["type"] for column in result["columns"]] == [
        "whole number", "decimal number", "decimal number", "decimal number", "decimal number",
        "decimal number", "decimal number", "whole number", "yes/no", "date", "time", "date and time",
        "date and time", "text", "text", "text", "text", "blob", "blob",
    ]  # fmt: skip
    assert result["rows"][0] == [
        "9007199254740993", "-12.50", "9" * 38, "8.9e+100", "1.25", "1.1", "1.5", "200", "true",
        "2026-01-31", "23:59:59", "2026-01-31 10:00:01.123456", "9999-12-31 23:59:59", 'é "x" 日',
        "20260131", "000012", "long é", "\\x01", "\\x02\\x03",
    ]  # fmt: skip
    assert result["rows"][1] == (
        ["2"] + [None] * 10 + ["0001-01-01 00:00:00", None, "", "00000000"] + [None] * 4
    )
    # Two columns with one name, and names that HANA makes itself.
    twice = "SELECT 1 AS a, 2 AS a, 1 + 1, CURRENT_TIMESTAMP, TO_DECIMAL(0.5) FROM dummy"
    result = sql(admin, f"FROM remote_query('erp', '{twice}')")
    assert result["error"] is None
    assert [result["rows"][0][i] for i in (0, 1, 2, 4)] == ["1", "2", "2", "0.5"]


def test_as_a_table(admin, erp):
    columns = admin.get("/api/connections/erp/columns", params={"schema": "SHOP", "table": "ORDERS"})
    kinds = {one["name"]: (one["type"], one["kind"], one["key"]) for one in columns.json()}
    assert kinds["ID"] == ("bigint", "number", True)
    assert kinds["MADE_SECOND"] == ("datetime", "time", False)
    assert kinds["SMALL"] == ("decimal", "number", False)
    for where, rows in (
        ("id = 2", 1),
        ("id > 2 AND amount <= -12.5", 1),
        ("note = 'é \"x\" 日'", 1),
        ("note IN ('', 'b')", 1),
        ("erdat >= '20260101'", 1),
        ("erdat BETWEEN '20260131' AND '20260201'", 1),
        ("erdat > '20260131'", 0),
        ("matnr = '000012'", 1),
        ("matnr = '12'", 0),
        ("day = '2026-01-31'", 1),
        ("made = '2026-01-31 10:00:01.123456'", 1),
        ("made < '2026-01-31'", 1),
        ("made_second > '9999-12-31'", 1),
        ("long_note = 'long é'", 1),
        ("paid", 1),
    ):
        result = sql(admin, f"SELECT id, note FROM erp.shop.orders WHERE {where}")
        assert result["error"] is None and len(result["rows"]) == rows, (where, result["error"])
    assert sql(admin, "SELECT count(*) FROM erp.shop.orders")["rows"] == [["2"]]
    assert sql(admin, 'SELECT sum("/BIC/ZQTY") FROM erp.shop."/BIC/AZSALES00"')["rows"] == [["1.500"]]


@pytest.mark.parametrize("moment", ["TIMESTAMP", "SECONDDATE"])
def test_the_same_answers(admin, erp, owner, moment):
    owner.do(
        f"""CREATE COLUMN TABLE shop.things ("id" INT, "name" NVARCHAR(20), "day" DATE, "came" {moment},
                "amount" DECIMAL(10, 3), "ratio" DOUBLE)"""
    )
    try:
        for row in ROWS.split("),"):
            owner.do(f"INSERT INTO shop.things VALUES {row.strip().rstrip(')')})")
        same_answers(admin, "erp.shop.Things", "erp", "SELECT * FROM shop.things")
    finally:
        owner.do("DROP TABLE shop.things")


def test_calculation_views(admin, erp):
    view = 'erp._SYS_BIC."sales/CV_SALES"'

    def ask(query: str) -> list:
        result = sql(admin, query)
        assert result["error"] is None, result["error"]
        return result["rows"]

    assert ask(f"FROM {view} ORDER BY ALL") == [
        ["EU", "2025", "10.50"],
        ["EU", "2026", "21.00"],
        ["US", "2026", "5.00"],
    ]
    assert ask(f"SELECT region, sum(amount) FROM {view} GROUP BY ALL ORDER BY 1") == [
        ["EU", "31.50"],
        ["US", "5.00"],
    ]
    assert ask(f"SELECT region, sum(amount) FROM {view} WHERE year = '2026' GROUP BY ALL ORDER BY 1") == [
        ["EU", "21.00"],
        ["US", "5.00"],
    ]
    assert ask("FROM remote_query('erp', 'SELECT COUNT(*) FROM shop.one_day(''20260131'')')") == [["1"]]


def test_large_results(admin, erp):
    numbers = """SELECT element_number AS n, element_number * 2 AS m, RPAD(element_number, 40, ''x'') AS text
        FROM SERIES_GENERATE_INTEGER(1, 0, 90000)"""
    result = sql(
        admin,
        f"""SELECT count(*), sum(n), sum(m), count(DISTINCT text), min(length(text)),
                (SELECT count(*) FROM remote_query('erp', 'SELECT 1 AS x FROM shop.orders WHERE 1 = 0'))
            FROM remote_query('erp', '{numbers}')""",
    )
    assert result["error"] is None
    assert result["rows"] == [["90000", "4050045000", "8100090000", "90000", "40", "0"]]


def test_never_writes(admin, erp, owner):
    for query in (
        "DELETE FROM shop.orders",
        "SELECT 1 AS a FROM shop.orders; DELETE FROM shop.orders",
        "SELECT 1 AS a FROM dummy) AS x; DELETE FROM shop.orders; SELECT * FROM (SELECT 1 FROM dummy",
        "DO BEGIN DELETE FROM shop.orders; END",
        "CREATE COLUMN TABLE more (x INT)",
        "INSERT INTO shop.orders (id) VALUES (9)",
        "COMMIT",
        "SET TRANSACTION READ WRITE",
        "SELECT shop.numbers.NEXTVAL FROM dummy",
        "SELECT * FROM shop.orders FOR UPDATE",
        "",
    ):
        result = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
        assert result["status"] == "failed", query
    count = "FROM remote_query('erp', 'SELECT COUNT(*) AS n FROM shop.orders')"
    assert sql(admin, count)["rows"] == [["2"]]
    assert owner.get("SELECT COUNT(*) AS n FROM sys.tables WHERE schema_name = 'READER'") == [{"N": 0}]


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
    secure = ERP | {"name": "secure", "encryption": "required"}
    # HANA makes a certificate itself, so nobody else knows its issuer.
    assert admin.post("/api/connections", json=secure).status_code == 201
    assert sql(admin, "SELECT count(*) FROM secure.shop.orders")["rows"] == [["2"]]
    refused = admin.post("/api/connections", json=secure | {"name": "other", "encryption": "verified"})
    assert refused.status_code == 422 and "certificate" in refused.json()["detail"]
    # As in SAP HANA Cloud, where nothing else than TLS works.
    with behind_tls(tmp_path, HOST, PORT) as port:
        cloud = secure | {"name": "cloud", "host": "127.0.0.1", "port": port}
        assert admin.post("/api/connections", json=cloud).status_code == 201
        started = time.monotonic()
        refused = admin.post("/api/connections", json=cloud | {"name": "other", "encryption": "none"})
        assert refused.status_code == 422 and time.monotonic() - started < 30


def test_stop(admin, erp, owner):
    run_id, done = str(uuid.uuid4()), {}
    slow = """SELECT * FROM remote_query('erp', 'SELECT COUNT(*) FROM sys.view_columns a, sys.view_columns b,
        sys.view_columns c WHERE a.column_name < b.column_name || c.column_name')"""

    def running_there() -> int:
        return owner.get(
            """SELECT COUNT(*) AS n FROM sys.m_active_statements s JOIN sys.m_connections c
               ON c.connection_id = s.connection_id AND c.host = s.host AND c.port = s.port
               WHERE c.user_name = 'READER' AND s.statement_status = 'ACTIVE'"""
        )[0]["N"]

    def work():
        done.update(admin.post("/api/runs", json={"id": run_id, "sql": slow}).json())

    thread = threading.Thread(target=work)
    started = time.monotonic()
    thread.start()
    time.sleep(1.5)
    assert running_there()
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    thread.join(15)
    assert done["status"] == "stopped" and time.monotonic() - started < 10
    for _ in range(50):
        if not running_there():
            return
        time.sleep(0.1)
    raise AssertionError("The query still runs in HANA.")
