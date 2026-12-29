"""Snowflake and BigQuery, with stand-ins for both."""

import json
import threading
import time
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from lakedojo import google_account

from .fake_warehouses import FakeBigQuery, FakeSnowflake
from .test_catalog import make_schema
from .test_connections import sql

ACCOUNT = "reader@my-shop.iam.gserviceaccount.com"
ORDERS = """
    CREATE SCHEMA IF NOT EXISTS {schema};
    CREATE TABLE {schema}.{orders} AS SELECT range AS {id}, (range / 4)::decimal(12, 2) AS amount,
        0.5::double AS half, range = 1 AS paid, DATE '1969-12-30' AS day,
        TIMESTAMPTZ '2026-02-03 04:05:06.5Z' AS made, TIMESTAMP '1969-02-03 04:05:06' AS wall,
        [1, NULL, 3] AS tags, {{'a': 1, 'b': ['x']}} AS about, 'é"' || range AS note, '\\x01'::blob AS raw,
        TIME '04:05:06' AS clock
    FROM range(100);
    CREATE VIEW {schema}.few AS SELECT {id} FROM {schema}.{orders} LIMIT 3;
    CREATE TABLE {schema}.empty (id bigint, note text)"""


@pytest.fixture(scope="module")
def google_key():
    private = rsa.generate_private_key(65537, 2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return json.dumps({"client_email": ACCOUNT, "private_key": private.decode()})


@pytest.fixture
def snow():
    fake = FakeSnowflake()
    fake.db.execute(ORDERS.format(schema='"PUBLIC"', orders='"ORDERS"', id='"ID"'))
    yield fake
    fake.close()


@pytest.fixture
def big(monkeypatch):
    fake = FakeBigQuery()
    fake.db.execute(ORDERS.format(schema="sales", orders="orders", id="id"))
    monkeypatch.setattr(google_account, "TOKEN", f"http://127.0.0.1:{fake.port}/token")
    yield fake
    fake.close()


@pytest.fixture(params=["snowflake", "bigquery"])
def settings(request, google_key):
    if request.param == "snowflake":
        fake = request.getfixturevalue("snow")
        more = {"database": "shop", "username": "small", "password": FakeSnowflake.TOKEN}
    else:
        fake = request.getfixturevalue("big")
        more = {"database": "my-shop", "username": ACCOUNT, "password": google_key}
    about = {"name": "far", "kind": request.param, "host": "127.0.0.1", "encryption": "none"}
    return fake, {**about, "port": fake.port, **more}


@pytest.fixture
def far(admin, settings):
    fake, body = settings
    reply = admin.post("/api/connections", json=body)
    assert reply.status_code == 201, reply.text
    fake.kind = body["kind"]
    fake.schema, fake.orders = ("PUBLIC", "ORDERS") if fake.kind == "snowflake" else ("sales", "orders")
    return fake


def test_lists_and_columns_cost_nothing(admin, far):
    tables = {(t["schema"], t["name"], t["view"]) for t in admin.get("/api/connections/far/tables").json()}
    if far.kind == "snowflake":
        tables = {one for one in tables if one[0] == "PUBLIC"}
    assert tables == {
        (far.schema, far.orders, False),
        (far.schema, "empty", False),
        (far.schema, "few", True),
    }
    columns = admin.get(f"/api/connections/far/columns?schema={far.schema}&table={far.orders}").json()
    seen = {c["name"].lower(): (c["type"], c["kind"], c["key"]) for c in columns}
    assert seen["id"] == ("numeric" if far.kind == "snowflake" else "bigint", "number", True)
    assert seen["made"] == ("timestamp_tz" if far.kind == "snowflake" else "timestamp", "time", False)
    assert seen["wall"] == ("timestamp_ntz" if far.kind == "snowflake" else "datetime", "time", False)
    assert not far.queries


def test_types(admin, far):
    where = f"schema={far.schema}&table={far.orders}"
    shown = admin.get(f"/api/connections/far/preview?{where}").json()
    assert len(shown["rows"]) == 50, shown
    assert shown["rows"][1] == [
        "1", "0.25" + "0" * 7 * (far.kind == "bigquery"), "0.5", "true", "1969-12-30",
        "2026-02-03 04:05:06.5+00", "1969-02-03 04:05:06", "[1, null, 3]", '{"a": 1, "b": ["x"]}', 'é"1',
        "\\x01", "04:05:06",
    ]  # fmt: skip
    # In BigQuery the first rows of a table are free.
    assert bool(far.queries) == (far.kind == "snowflake")
    few = admin.get(f"/api/connections/far/preview?schema={far.schema}&table=few").json()
    assert few["rows"] == [["0"], ["1"], ["2"]]
    empty = admin.get(f"/api/connections/far/preview?schema={far.schema}&table=empty").json()
    assert empty["rows"] == [] and [c["name"] for c in empty["columns"]] == ["id", "note"]


def test_many_pages(admin, far):
    far.page = 1500
    result = sql(
        admin, "SELECT count(*), sum(n) FROM remote_query('far', 'SELECT range AS n FROM range(10000);')"
    )
    assert result["rows"] == [["10000", "49995000"]], result


def test_as_a_table(admin, far):
    make_schema(admin, "own")
    result = sql(
        admin,
        f"SELECT id, note FROM far.{far.schema.lower()}.{far.orders.lower()} WHERE id > 7 "
        "AND made >= '2026-02-01' AND wall < '2020-01-01' AND day = '1969-12-30' ORDER BY id LIMIT 2",
    )
    assert result["rows"] == [["8", 'é"8'], ["9", 'é"9']], result
    [query] = [query["sql"] for query in far.queries.values()]
    assert "WHERE" in query and query.count(" AND ") == 3, query
    assert sql(admin, f"SELECT count(*) FROM far.{far.schema}.{far.orders}")["rows"] == [["100"]]
    key = "ID" if far.kind == "snowflake" else "id"
    place = f'"{far.schema}"."{far.orders}"' if far.kind == "snowflake" else "sales.orders"
    for _ in range(2):
        copied = f"""COPY INTO own.orders FROM remote_query('far', 'SELECT * FROM {place}')
                     NEW ROWS BY made KEY {key}"""
        assert sql(admin, copied)["status"] == "done", sql(admin, copied)
    assert sql(admin, "SELECT count(*), max(half) FROM own.orders")["rows"] == [["100", "0.5"]]


@pytest.mark.parametrize(
    "query",
    ["DROP TABLE x", "SELECT 1) AS a; DROP TABLE x; SELECT * FROM (SELECT 1", "SELECT 1; SELECT 2"],
)
def test_only_a_select(admin, far, query):
    far.db.execute("CREATE TABLE x AS SELECT 1 AS y")
    result = sql(admin, f"SELECT * FROM remote_query('far', '{query}')")
    assert result["status"] == "failed" and "far: " in result["error"]
    assert far.db.execute("SELECT * FROM x").fetchall() == [(1,)]


def test_wrong_settings(admin, settings):
    fake, body = settings

    def refused(**change):
        reply = admin.post("/api/connections", json=body | change)
        assert reply.status_code == 422, reply.text
        assert not fake.queries
        return reply.json()["detail"]

    if body["kind"] == "snowflake":
        assert "doesn't accept this access token" in refused(password="wrong")
        assert "no warehouse called huge" in refused(username="huge")
        assert "no database called nope" in refused(database="nope")
    else:
        assert "whole JSON file" in refused(password="wrong")
        assert "another service account" in refused(username="me@example.com")
        assert "Access Denied" in refused(database="other")


def test_stopping_also_stops_it_there(admin, far):
    far.waits = 10**6
    number, results = str(uuid.uuid4()), []
    body = {"id": number, "sql": "FROM remote_query('far', 'SELECT 1 AS x')"}
    thread = threading.Thread(target=lambda: results.append(admin.post("/api/runs", json=body).json()))
    thread.start()
    while not far.queries:
        time.sleep(0.05)
    admin.post(f"/api/runs/{number}/stop")
    thread.join(10)
    assert results[0]["status"] == "stopped"
    assert far.canceled == ["q0"]
