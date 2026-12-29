"""Needs the server in oracle.yml, and is skipped without it."""

import asyncio
import socket
import ssl
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import oracledb
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID

from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run

HOST, PORT = "localhost", 51521
CRM = {
    "name": "erp",
    "kind": "oracle",
    "host": HOST,
    "port": PORT,
    "database": "FREEPDB1",
    "username": "lakedojo_reader",
    "password": "Hunter2-é' x;",
    "encryption": "none",
}


def running() -> bool:
    try:
        socket.create_connection((HOST, PORT), 1).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not running(), reason="tests/oracle.yml is not running")


def as_owner():
    return oracledb.connect(
        user="system", password="Test-only-1", host=HOST, port=PORT, service_name="FREEPDB1"
    )


@pytest.fixture(scope="session")
def other_database():
    """A database of someone else, with an account that could also write in one table."""
    with as_owner() as con, con.cursor() as cursor:
        for part in (
            "DROP USER IF EXISTS lakedojo_reader CASCADE",
            "DROP USER IF EXISTS lakedojo_shop CASCADE",
            'DROP USER IF EXISTS "Odd one" CASCADE',
            "CREATE USER lakedojo_shop NO AUTHENTICATION QUOTA UNLIMITED ON users",
            'CREATE USER "Odd one" NO AUTHENTICATION QUOTA UNLIMITED ON users',
            'CREATE USER lakedojo_reader IDENTIFIED BY "Hunter2-é\' x;" QUOTA UNLIMITED ON users',
            "ALTER SESSION SET CURRENT_SCHEMA = lakedojo_shop",
            """CREATE TABLE orders (id NUMBER(18) PRIMARY KEY, amount NUMBER(12, 2), big NUMBER(38),
                   price NUMBER, hundreds NUMBER(5, -2), tiny NUMBER(2, 5), ratio BINARY_DOUBLE,
                   small BINARY_FLOAT, paid BOOLEAN, day DATE, made TIMESTAMP(6) WITH TIME ZONE,
                   seen TIMESTAMP WITH LOCAL TIME ZONE, new TIMESTAMP(9), note NVARCHAR2(50), long_note CLOB,
                   code CHAR(3), extra JSON, place VECTOR(2, FLOAT32), raw_one RAW(5), raw_two BLOB,
                   wait INTERVAL DAY TO SECOND(0),
                   years INTERVAL YEAR TO MONTH, country VARCHAR2(20))""",
            """INSERT INTO orders VALUES
                 (900719925474099301, 12.5, 99999999999999999999999999999999999999, 12.3456, 1234, 0.00099,
                    1.25, 1.1, TRUE, DATE '2026-01-31',
                    TIMESTAMP '2026-01-31 10:00:00 Europe/Paris', TIMESTAMP '2026-01-31 10:00:00 +02:00',
                    TIMESTAMP '2026-01-31 10:00:01.123456789', UNISTR('\\00e9 "x" \\65e5'), 'long é', 'a',
                    '{"a": [1, 2]}', '[1.5, 2]', '01', '0203', INTERVAL '1 02:03:04' DAY TO SECOND,
                    INTERVAL '2-3' YEAR TO MONTH, 'Peru')""",
            "INSERT INTO orders (id) VALUES (2)",
            "CREATE TABLE secret (x NUMBER(5))",
            "CREATE SEQUENCE numbers",
            """CREATE FUNCTION clean RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN
                   DELETE FROM orders; COMMIT; RETURN 1; END;""",
            """CREATE FUNCTION clean_here RETURN NUMBER IS BEGIN DELETE FROM orders; RETURN 1; END;""",
            'CREATE VIEW "Odd one"."My new view" AS SELECT CAST(1 AS NUMBER(3)) AS "A b" FROM dual',
            "GRANT CREATE SESSION, CREATE TABLE TO lakedojo_reader",
            "GRANT SELECT, INSERT, UPDATE, DELETE, ALTER ON orders TO lakedojo_reader",
            "GRANT SELECT ON numbers TO lakedojo_reader",
            "GRANT EXECUTE ON clean_here TO lakedojo_reader",
            'GRANT SELECT ON "Odd one"."My new view" TO lakedojo_reader',
        ):
            cursor.execute(part)
        con.commit()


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
        assert "Hunter2" not in reply.text and "None" not in reply.text and "docs.oracle" not in reply.text
        return reply.json()["detail"]

    assert "refused" in refused(port=1)
    assert "ORA-01017" in refused(password="wrong")
    assert "nothing" in refused(database="nothing")
    assert "no encryption on this port" in refused(encryption="required")
    assert "no encryption on this port" in refused(encryption="verified")
    # Something else answers there.
    refused(port=55432)


def test_tables_and_preview(admin, erp):
    tables = admin.get("/api/connections/erp/tables").json()
    assert [(t["schema"], t["name"], t["view"]) for t in tables] == [
        ("LAKEDOJO_SHOP", "ORDERS", False),
        ("Odd one", "My new view", True),
    ]
    odd = {"schema": "Odd one", "table": "My new view"}
    assert admin.get("/api/connections/erp/preview", params=odd).json() == {
        "columns": [{"name": "A b", "type": "whole number"}],
        "rows": [["1"]],
    }
    hidden = {"schema": "LAKEDOJO_SHOP", "table": "SECRET"}
    assert admin.get("/api/connections/erp/preview", params=hidden).status_code == 404
    refused = sql(admin, "FROM remote_query('erp', 'SELECT * FROM lakedojo_shop.secret')")["error"]
    assert "ORA-00942" in refused and "docs.oracle" not in refused


def test_types(admin, erp):
    query = "SELECT * FROM lakedojo_shop.orders ORDER BY id DESC;"
    result = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
    assert result["error"] is None
    assert [column["type"] for column in result["columns"]] == [
        "whole number", "decimal number", "decimal number", "decimal number", "whole number",
        "decimal number", "decimal number", "decimal number", "yes/no", "date and time", "date and time",
        "date and time", "date and time", "text", "text", "text", "text", "text", "blob", "blob", "text",
        "text", "text",
    ]  # fmt: skip
    assert result["rows"][0] == [
        "900719925474099301", "12.50", "9" * 38, "12.3456", "1200", "0.00099", "1.25", "1.1", "true",
        "2026-01-31 00:00:00", "2026-01-31 09:00:00+00", "2026-01-31 08:00:00+00",
        "2026-01-31 10:00:01.123456", 'é "x" 日', "long é", "a  ", '{"a":[1,2]}', "[1.5E+000,2.0E+000]",
        "\\x01", "\\x02\\x03", "+01 02:03:04", "+02-03", "Peru",
    ]  # fmt: skip
    assert result["rows"][1] == ["2"] + [None] * 22


def test_as_a_table(admin, erp):
    columns = admin.get("/api/connections/erp/columns", params={"schema": "LAKEDOJO_SHOP", "table": "ORDERS"})
    kinds = {one["name"]: (one["type"], one["kind"], one["key"]) for one in columns.json()}
    assert kinds["ID"] == ("numeric", "number", True)
    assert kinds["DAY"] == ("datetime", "time", False)
    assert kinds["MADE"] == ("timestamptz", "time", False)
    for where, rows in (
        ("id = 2", 1),
        ("id > 2 AND amount >= 12.5", 1),
        ("country = 'Peru'", 1),
        ("country = 'peru'", 0),
        ("code = 'a  '", 1),
        ("day = '2026-01-31'", 1),
        ("day > '2026-01-31'", 0),
        ("day >= '2026-01-31 00:00:00'", 1),
        ("made = '2026-01-31 09:00:00+00'", 1),
        ("made < '2026-01-31'", 0),
        ("made > '2026-01-30'", 1),
        ("new >= '2026-01-31 10:00:01.123456'", 1),
        ("new = '2026-01-31 10:00:01.123456'", 1),
        ("note = 'é \"x\" 日'", 1),
        ("note IS NOT NULL", 1),
        ("long_note = 'long é'", 1),
    ):
        result = sql(admin, f"SELECT id, note FROM erp.lakedojo_shop.orders WHERE {where}")
        assert result["error"] is None and len(result["rows"]) == rows, (where, result["error"])
    assert sql(admin, "SELECT count(*) FROM erp.lakedojo_shop.orders")["rows"] == [["2"]]
    assert len(sql(admin, "SELECT * FROM erp.lakedojo_shop.orders LIMIT 1")["rows"]) == 1
    assert sql(admin, 'SELECT "A b" FROM erp."Odd one"."My new view"')["rows"] == [["1"]]


def test_large_results(admin, erp):
    numbers = "SELECT level AS n, level * 2 AS m FROM dual CONNECT BY level <= 40000"
    result = sql(
        admin,
        f"""SELECT count(*), sum(n)::BIGINT, sum(m)::BIGINT,
                (SELECT count(*) FROM remote_query('erp', 'SELECT 1 AS x FROM dual WHERE 1 = 0'))
            FROM remote_query('erp', '{numbers}')""",
    )
    assert result["error"] is None
    assert result["rows"] == [["40000", "800020000", "1600040000", "0"]]


def test_never_writes(admin, erp):
    for query in (
        "DELETE FROM lakedojo_shop.orders",
        "SELECT 1 AS a FROM dual; DELETE FROM lakedojo_shop.orders",
        "SELECT 1 AS a FROM dual) x; DELETE FROM lakedojo_shop.orders --",
        "SELECT * FROM lakedojo_shop.orders FOR UPDATE",
        "SELECT * FROM lakedojo_shop.orders) FOR UPDATE --",
        "BEGIN DELETE FROM lakedojo_shop.orders; COMMIT; END;",
        "SELECT lakedojo_shop.clean_here AS n FROM dual",
        """WITH FUNCTION f RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION;
           BEGIN DELETE FROM lakedojo_shop.orders; COMMIT; RETURN 1; END; SELECT f FROM dual""",
        "TRUNCATE TABLE lakedojo_shop.orders",
        "CREATE TABLE more (x NUMBER)",
        "SELECT lakedojo_shop.numbers.NEXTVAL AS n FROM dual",
        "/*",
        "",
    ):
        result = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
        assert result["status"] == "failed", query
    count = "FROM remote_query('erp', 'SELECT COUNT(*) AS n FROM lakedojo_shop.orders')"
    assert sql(admin, count)["rows"] == [["2.0"]]
    with as_owner() as con, con.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM all_tables WHERE owner = 'LAKEDOJO_READER'")
        assert cursor.fetchall() == [(0,)]


def test_copied_by_a_job(admin, erp):
    make_schema(admin)
    copy = """COPY INTO sales.orders
        FROM remote_query('erp', 'SELECT * FROM lakedojo_shop.orders')
        NEW ROWS BY {} KEY id"""
    for column in ("day", "made", "new", "id"):
        admin.delete("/api/schemas/sales/tables/orders")
        job_id = job(admin, item(admin, f"Copy {column}", copy.format(column)))
        for _ in range(2):
            assert run(admin, job_id)["error"] is None, column
        table = admin.get("/api/schemas/sales/tables/orders").json()
        assert table["row_count"] == 2 and table["columns"][1]["type"] == "decimal number"


def test_stop(admin, erp):
    run_id, done = str(uuid.uuid4()), {}
    slow = """SELECT * FROM remote_query('erp', 'SELECT COUNT(*) AS n FROM all_objects a
        CROSS JOIN all_objects b CROSS JOIN all_objects c')"""

    def running_there() -> int:
        with as_owner() as con, con.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) FROM v$session WHERE username = 'LAKEDOJO_READER' AND status = 'ACTIVE'"
            )
            return cursor.fetchall()[0][0]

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
    raise AssertionError("The query still runs in Oracle.")


@contextmanager
def behind_tls(tmp_path, host: str, port: int):
    """The same server behind TLS, with a certificate that it made itself."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder(name, name, key.public_key(), x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    file = tmp_path / "server.pem"
    secret = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    file.write_bytes(secret + certificate.public_bytes(Encoding.PEM))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(file)

    async def copy(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        writer.close()

    async def answer(reader, writer):
        there = await asyncio.open_connection(host, port)
        await asyncio.gather(copy(reader, there[1]), copy(there[0], writer))

    loop = asyncio.new_event_loop()
    server = loop.run_until_complete(asyncio.start_server(answer, "127.0.0.1", 0, ssl=context))
    threading.Thread(target=loop.run_forever, daemon=True).start()
    yield server.sockets[0].getsockname()[1]
    loop.call_soon_threadsafe(loop.stop)


def test_encryption(admin, erp, tmp_path):
    with behind_tls(tmp_path, HOST, PORT) as port:
        secure = CRM | {"name": "secure", "host": "127.0.0.1", "port": port, "encryption": "required"}
        assert admin.post("/api/connections", json=secure).status_code == 201
        assert sql(admin, "SELECT count(*) FROM secure.lakedojo_shop.orders")["rows"] == [["2"]]
        refused = admin.post("/api/connections", json=secure | {"name": "other", "encryption": "verified"})
        assert refused.status_code == 422 and "certificate" in refused.json()["detail"].lower()
