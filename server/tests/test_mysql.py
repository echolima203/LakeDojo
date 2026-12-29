"""Needs the servers in mysql.yml, and is skipped without them."""

import threading
import time
import uuid

import pymysql
import pytest

from lakedojo.connections import open_remote
from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run

PORTS = {"mysql": 53306, "mariadb": 53307}
SHOP = {
    "name": "shop",
    "kind": "mysql",
    "host": "127.0.0.1",
    "database": "Shop `1`",
    "username": "reader",
    "password": "Hunter2-é' x;",
    "encryption": "required",
}


def as_owner(port: int, database: str | None = None):
    return pymysql.connect(
        host="127.0.0.1", port=port, user="root", password="Test-only-1", database=database, autocommit=True
    )


@pytest.fixture(scope="session", params=PORTS)
def other_database(request):
    """A database of someone else, with an account that could also write."""
    port = PORTS[request.param]
    try:
        as_owner(port).close()
    except pymysql.Error:
        pytest.skip("tests/mysql.yml is not running")
    with as_owner(port) as con, con.cursor() as cursor:
        for part in (
            "SET SESSION sql_mode = ''",
            "SET GLOBAL log_bin_trust_function_creators = 1",
            "DROP DATABASE IF EXISTS `Shop ``1```",
            "DROP DATABASE IF EXISTS hidden",
            "DROP USER IF EXISTS reader",
            "CREATE USER reader IDENTIFIED BY 'Hunter2-é'' x;'",
            "CREATE DATABASE `Shop ``1``` CHARACTER SET utf8mb4",
            "CREATE DATABASE hidden",
            "CREATE TABLE hidden.secret (x int)",
            "USE `Shop ``1```",
            """CREATE TABLE orders (id bigint, big bigint unsigned, amount decimal(12, 2),
                   whole decimal(38, 0) unsigned, huge decimal(65, 10), ratio double, small float,
                   paid boolean, day date, made timestamp NULL, wall datetime(6), t time(3), y year,
                   note text, code char(5), size enum('S', 'M'), extra json, raw varbinary(5),
                   photo blob, bits bit(8), latin varchar(10) CHARACTER SET latin1)""",
            "SET time_zone = '+02:00'",
            """INSERT INTO orders VALUES
                 (9007199254740993, 18446744073709551615, -12.5, 99999999999999999999999999999999999999,
                    1.5, 1.25, 1.5, 1, '2026-01-31', '2026-01-31 10:00', '2026-01-31 10:00:01.123456',
                    '-30:11:00.5', 2026, 'é "x" 日本 🙂', 'ab', 'M', '{"a": 1}', 0x01, 0xFF, 5, 'é'),
                 (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '0000-00-00', NULL, '0000-00-00', NULL,
                    NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL)""",
            "CREATE VIEW `My ``new`` view` AS SELECT 1 AS `A b`",
            "CREATE PROCEDURE clean() DELETE FROM orders",
            """CREATE FUNCTION sneaky() RETURNS int MODIFIES SQL DATA
               BEGIN DELETE FROM orders; RETURN 1; END""",
            "GRANT ALL ON `Shop ``1```.* TO reader",
            "GRANT FILE, PROCESS ON *.* TO reader",
        ):
            cursor.execute(part)
    return port


@pytest.fixture
def shop(admin, other_database):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=SHOP | {"port": other_database})
    assert reply.status_code == 201, reply.text
    return other_database


def test_only_working_connections_are_saved(admin, shop):
    def refused(**change) -> str:
        reply = admin.post("/api/connections", json=SHOP | {"name": "other", "port": shop} | change)
        assert reply.status_code == 422 and "Can't connect to other" in reply.text
        assert "Hunter2" not in reply.text
        return reply.json()["detail"]

    assert "refused" in refused(port=1)
    assert "Access denied" in refused(password="wrong")
    assert "nothing" in refused(database="nothing")
    # The certificate of this server is one that it made itself.
    assert "certificate" in refused(encryption="verified")
    # Something else answers there.
    refused(port=55432)


def test_line_is_encrypted(admin, shop):
    def cipher() -> str:
        with open_remote(app.state, admin.get("/api/me").json(), "shop").open() as session:
            with session.con.cursor() as cursor:
                cursor.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                return cursor.fetchall()[0][1]

    assert cipher()
    same = {key: SHOP[key] for key in ("host", "database", "username", "password")} | {"port": shop}
    assert admin.put("/api/connections/shop", json=same | {"encryption": "none"}).status_code == 200
    assert not cipher()


def test_tables_and_preview(admin, shop):
    tables = admin.get("/api/connections/shop/tables").json()
    assert [(t["schema"], t["name"]) for t in tables] == [
        ("Shop `1`", "My `new` view"),
        ("Shop `1`", "orders"),
    ]
    odd = {"schema": "Shop `1`", "table": "My `new` view"}
    assert admin.get("/api/connections/shop/preview", params=odd).json() == {
        "columns": [{"name": "A b", "type": "whole number"}],
        "rows": [["1"]],
    }
    hidden = {"schema": "hidden", "table": "secret"}
    assert admin.get("/api/connections/shop/preview", params=hidden).status_code == 404
    assert "denied" in sql(admin, "FROM remote_query('shop', 'SELECT * FROM hidden.secret')")["error"]


def test_types(admin, shop):
    result = sql(admin, "SELECT * FROM remote_query('shop', 'SELECT * FROM orders ORDER BY id DESC;')")
    assert result["error"] is None
    assert [column["type"] for column in result["columns"]] == [
        "whole number", "decimal number", "decimal number", "decimal number", "decimal number",
        "decimal number", "decimal number", "whole number", "date", "date and time", "date and time",
        "text", "whole number", "text", "text", "text", "text", "blob", "blob", "blob", "text",
    ]  # fmt: skip
    assert result["rows"][0] == [
        "9007199254740993", "18446744073709551615", "-12.50", "9" * 38, "1.5", "1.25", "1.5", "1",
        "2026-01-31", "2026-01-31 08:00:00+00", "2026-01-31 10:00:01.123456", "-30:11:00.500", "2026",
        'é "x" 日本 🙂', "ab", "M", '{"a": 1}', "\\x01", "\\xFF", "\\x05", "é",
    ]  # fmt: skip
    assert result["rows"][1] == ["2"] + [None] * 20


def test_large_results_and_names(admin, shop):
    digits = " UNION ALL ".join(f"SELECT {n} AS d" for n in range(10))
    numbers = f"""WITH t AS ({digits})
        SELECT a.d + 10 * b.d + 100 * c.d + 1000 * e.d + 10000 * f.d AS n, 1 AS n, a.d %% 7 AS `N%%s `
        FROM t a, t b, t c, t e, t f WHERE f.d < 4""".replace("%%", "%")
    result = sql(
        admin,
        f"""WITH r AS (FROM remote_query('shop', '{numbers}'))
            SELECT count(*), sum(n), sum(n_2), sum("N%s "),
                (SELECT count(*) FROM remote_query('shop', 'SELECT 1 AS x FROM orders WHERE 1 = 0'))
            FROM r""",
    )
    assert result["error"] is None
    assert result["rows"] == [["40000", "799980000", "40000", "96000", "0"]]


def test_never_writes(admin, shop):
    for query in (
        "DELETE FROM orders",
        "SELECT 1 AS a; DELETE FROM orders",
        "COMMIT",
        "SET SESSION TRANSACTION READ WRITE",
        "INSERT INTO orders (id) VALUES (9)",
        "WITH gone AS (SELECT * FROM orders) DELETE FROM orders",
        "CALL clean()",
        "SELECT sneaky()",
        "TRUNCATE TABLE orders",
        "DROP TABLE orders",
        "CREATE TABLE more (x int)",
        "SELECT 1 INTO OUTFILE ''/tmp/lakedojo-1''",
        "SELECT 1 AS a, 2 AS a INTO OUTFILE ''/tmp/lakedojo-2''",
        "SELECT 1) AS a INTO OUTFILE ''/tmp/lakedojo-3'' -- ",
        "SELECT 1 /*!50000 INTO OUTFILE ''/tmp/lakedojo-4'' */",
        "SELECT 1 /*",
        "(SELECT 1 AS a) UNION (SELECT 2) INTO OUTFILE ''/tmp/lakedojo-5''",
        "SHOW TABLES",
        "",
    ):
        result = sql(admin, f"SELECT * FROM remote_query('shop', '{query}')")
        assert result["status"] == "failed", query
    message = sql(admin, "FROM remote_query('shop', 'DELETE FROM orders')")["error"]
    assert "Only one SELECT" in message
    assert sql(admin, "FROM remote_query('shop', 'SELECT COUNT(*) AS n FROM orders')")["rows"] == [["2"]]
    with as_owner(shop, "Shop `1`") as con, con.cursor() as cursor:
        cursor.execute("SHOW TABLES")
        assert len(cursor.fetchall()) == 2
        for number in range(1, 6):
            cursor.execute(f"SELECT LOAD_FILE('/tmp/lakedojo-{number}')")
            assert cursor.fetchall() == ((None,),), number


def test_copied_by_a_job(admin, shop):
    make_schema(admin)
    copy = """CREATE OR REPLACE TABLE sales.orders AS
        SELECT * FROM remote_query('shop', 'SELECT * FROM `Shop ``1```.`orders`')"""
    job_id = job(admin, item(admin, "Copy", copy))
    for _ in range(2):
        assert run(admin, job_id)["error"] is None
    table = admin.get("/api/schemas/sales/tables/orders").json()
    assert table["row_count"] == 2 and table["columns"][2]["type"] == "decimal number"


def test_stop(admin, shop):
    run_id, done = str(uuid.uuid4()), {}
    slow = """SELECT * FROM remote_query('shop', 'SELECT COUNT(*) AS n FROM information_schema.columns a,
        information_schema.columns b, information_schema.columns c WHERE a.column_name < b.table_name')"""

    def running_there() -> int:
        with as_owner(shop) as con, con.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM information_schema.processlist WHERE user = 'reader'")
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
    raise AssertionError("The query still runs in MySQL.")
