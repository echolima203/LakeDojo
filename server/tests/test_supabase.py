"""Supabase: what LakeDojo asks of the driver, and the real one in supabase.yml, skipped without it."""

import socket
import ssl
import threading
import time

import boto3
import psycopg
import pytest
from botocore.config import Config

from lakedojo import remote_postgresql
from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.remote import Remote

from .test_connections import sql

SHOP = {"name": "shop", "kind": "supabase", "host": "127.0.0.1", "encryption": "none", "database": "postgres"}
OWNER = SHOP | {"username": "postgres.testproject", "password": "test-only"}
READER = SHOP | {"username": "lakedojo_reader.testproject", "password": "reader-é' x"}
SESSION, TRANSACTION = 59432, 59543
FILES = {"kind": "supabase_storage", "host": "127.0.0.1", "port": 59500, "encryption": "none"}
FILES |= {
    "name": "files",
    "username": "test-only-key",
    "password": "test-only-secret",
    "database": "reports/2026",
}


def cloud(host: str, encryption: str = "verified") -> Remote:
    return Remote("shop", "supabase", host, 5432, "postgres", "postgres.abcd", "secret", encryption, True)


@pytest.fixture
def refused(monkeypatch):
    """The driver keeps its settings and fails with this message."""
    asked = {"message": "no"}

    def connect(**settings):
        asked.update(settings)
        raise psycopg.OperationalError(asked["message"])

    monkeypatch.setattr(remote_postgresql.psycopg, "connect", connect)
    return asked


@pytest.mark.parametrize("encryption", ["verified", "required", "none"])
def test_cloud_is_always_checked(refused, encryption):
    with pytest.raises(LakeError):
        cloud("aws-0-eu-central-1.pooler.supabase.com", encryption).open()
    assert refused["sslmode"] == "verify-full"
    context = ssl.create_default_context(cafile=refused["sslrootcert"])
    (known,) = [
        c for c in context.get_ca_certs() if ("commonName", "Supabase Root 2021 CA") in c["subject"][-1]
    ]
    assert ssl.cert_time_to_seconds(known["notAfter"]) > time.time()


def test_similar_names_are_not_the_cloud(refused):
    for host in ("evilsupabase.com", "supabase.com.example.com"):
        with pytest.raises(LakeError):
            cloud(host, "required").open()
        assert refused["sslmode"] == "require"


def test_failures_say_what_to_do(refused):
    def said(host, message):
        refused["message"] = message
        with pytest.raises(LakeError) as error:
            cloud(host).open()
        return str(error.value)

    pooler, direct = "aws-0-eu-central-1.pooler.supabase.com", "db.abcd.supabase.co"
    assert "paused" in said(pooler, "FATAL:  (ENOTFOUND) tenant/user postgres.abcd not found")
    assert "end with a dot" in said(pooler, "FATAL:  (ENOIDENTIFIER) no tenant identifier provided")
    assert "session pooler" in said(direct, "Network is unreachable")
    assert "session pooler" not in said(direct, 'FATAL:  password authentication failed for user "postgres"')


# The real one


@pytest.fixture(scope="session")
def project():
    with socket.socket() as door:
        if door.connect_ex(("127.0.0.1", SESSION)):
            pytest.skip("tests/supabase.yml is not running")
    where = "host=127.0.0.1 port=59000 dbname=postgres user=postgres password=test-only"
    with psycopg.connect(where, autocommit=True) as con:
        con.execute("DROP TABLE IF EXISTS public.orders, public.later")
        con.execute(
            """CREATE TABLE public.orders (id bigint PRIMARY KEY, total numeric(10, 2), made timestamptz);
               INSERT INTO public.orders
                   SELECT n, n * 0.5, '2026-01-31 10:00+00' FROM generate_series(1, 45000) n;
               ALTER TABLE public.orders ENABLE ROW LEVEL SECURITY"""
        )
        # As docs/connections.md says it.
        if not con.execute("SELECT 1 FROM pg_roles WHERE rolname = 'lakedojo_reader'").fetchone():
            # A new one each time would confuse the pooler, which still has connections of the old one.
            con.execute("CREATE ROLE lakedojo_reader LOGIN PASSWORD 'reader-é'' x' BYPASSRLS")
        con.execute(
            """GRANT USAGE ON SCHEMA public TO lakedojo_reader;
               GRANT SELECT ON ALL TABLES IN SCHEMA public TO lakedojo_reader;
               ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO lakedojo_reader"""
        )
        con.execute("CREATE TABLE public.later AS SELECT 1 AS x")


@pytest.fixture
def connect(admin, project):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")

    def make(settings, **more):
        return admin.post("/api/connections", json=settings | more)

    return make


@pytest.mark.parametrize("port", [SESSION, TRANSACTION])
@pytest.mark.parametrize("account", [OWNER, READER])
def test_reads_through_the_pooler(admin, connect, account, port):
    assert connect(account, port=port).status_code == 201
    tables = admin.get("/api/connections/shop/tables").json()
    assert [(t["schema"], t["name"]) for t in tables] == [("public", "later"), ("public", "orders")]
    preview = admin.get("/api/connections/shop/preview?schema=public&table=orders").json()
    assert len(preview["rows"]) == 50
    columns = admin.get("/api/connections/shop/columns?schema=public&table=orders").json()
    assert [(c["name"], c["key"]) for c in columns] == [("id", True), ("total", False), ("made", False)]
    # More rows than one part has.
    whole = sql(admin, "SELECT count(*), sum(total), max(made) FROM shop.public.orders")
    assert whole["rows"][0][:2] == ["45000", "506261250.00"], whole
    some = sql(admin, "SELECT * FROM remote_query('shop', 'SELECT id FROM orders WHERE id < 4')")
    assert some["row_count"] == 3


@pytest.mark.parametrize("port", [SESSION, TRANSACTION])
def test_never_writes_and_leaves_nothing_behind(admin, connect, port):
    assert connect(OWNER, port=port).status_code == 201
    for query in (
        "DELETE FROM orders",
        "SELECT set_config(''transaction_read_only'', ''off'', true)",
        "SELECT lo_create(0)",
    ):
        reply = sql(admin, f"SELECT * FROM remote_query('shop', '{query}')")
        assert reply["status"] == "failed", (query, reply)
    remote = Remote(port=port, **OWNER)
    with remote.open(minutes=0.01) as session:
        (row,) = next(session.read("SELECT current_setting('statement_timeout') AS t")).to_pylist()
        assert row == {"t": "600ms"}
        with pytest.raises(LakeError, match="statement timeout"):
            next(session.read("SELECT pg_sleep(20)"))
    for _ in range(6):
        with psycopg.connect(
            host="127.0.0.1", port=port, dbname="postgres", user=OWNER["username"], password=OWNER["password"]
        ) as other:
            asked = "SELECT current_setting('statement_timeout'), current_setting('transaction_read_only')"
            assert other.execute(asked).fetchone() == ("0", "off")


@pytest.mark.parametrize("port", [SESSION, TRANSACTION])
def test_stops_a_query(project, port):
    with Remote(port=port, **OWNER).open() as session:
        threading.Timer(1, session.cancel).start()
        started = time.monotonic()
        with pytest.raises(LakeError, match="cancel"):
            next(session.read("SELECT pg_sleep(20)"))
        assert time.monotonic() - started < 5


def test_reader_sees_only_its_own(admin, connect):
    assert connect(READER, port=SESSION).status_code == 201
    for table in ("auth.users", "storage.objects", "vault.decrypted_secrets"):
        assert "permission denied" in sql(admin, f"SELECT * FROM shop.{table}")["error"]


def test_wrong_details(connect):
    def said(**more):
        reply = connect(OWNER | {"port": SESSION} | more)
        assert reply.status_code == 422
        return reply.json()["detail"]

    assert "paused" in said(username="postgres.other")
    assert "end with a dot" in said(username="postgres")
    assert "password authentication failed" in said(password="wrong")


def test_files(admin, connect):
    address = f"http://127.0.0.1:{FILES['port']}/storage/v1/s3"
    client = boto3.client(
        "s3",
        endpoint_url=address,
        aws_access_key_id=FILES["username"],
        aws_secret_access_key=FILES["password"],
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    if not client.list_buckets()["Buckets"]:
        client.create_bucket(Bucket="reports")
    for name, content in {
        "2026/jan 1.csv": b"id,city\n1,Metz\n",
        "2026/feb.csv": b"id,city\n2,Lyon\n",
        "secret.csv": b"x\n1\n",
    }.items():
        client.put_object(Bucket="reports", Key=name, Body=content)
    reply = connect(FILES)
    assert reply.status_code == 201, reply.text
    assert [t["name"] for t in admin.get("/api/connections/files/tables").json()] == [
        "*.csv",
        "feb.csv",
        "jan 1.csv",
    ]
    assert sql(admin, "SELECT * FROM remote_files('files', 'jan 1.csv')")["rows"] == [["1", "Metz"]]
    assert sql(admin, "SELECT * FROM remote_files('files', '*.csv')")["row_count"] == 2
    assert sql(admin, "SELECT * FROM remote_files('files', '../secret.csv')")["status"] == "failed"
    assert "secret key is wrong" in connect(FILES, name="b", password="wrong-secret").text
    assert "may not list" in connect(FILES, name="b", username="wrong").text
    assert "no bucket" in connect(FILES, name="b", database="nothing").text
