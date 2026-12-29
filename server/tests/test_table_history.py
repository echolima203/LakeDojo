import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from lakedojo.main import app
from lakedojo.table_history import Tidying
from lakedojo.who_changed import noted


def run(client, sql):
    result = client.post("/api/runs", json={"id": str(uuid.uuid4()), "sql": sql}).json()
    assert result["status"] == "done", result["error"]
    return result


def rows(client, sql):
    return run(client, sql)["rows"]


ORDERS = "/api/schemas/shop/tables/orders"


def versions(client, place=ORDERS):
    return client.get(f"{place}/versions").json()["versions"]


@pytest.fixture
def shop(admin):
    admin.post("/api/schemas", json={"name": "shop"})
    run(admin, "CREATE TABLE shop.orders AS SELECT * FROM (VALUES (1, 'Paris'), (2, 'Rome')) t(id, city)")
    return admin


def test_history(shop):
    run(shop, "INSERT INTO shop.orders VALUES (3, 'Oslo')")
    run(shop, "UPDATE shop.orders SET city = 'Lyon' WHERE id = 1")
    run(shop, "DELETE FROM shop.orders WHERE id = 2")
    run(shop, "CREATE OR REPLACE TABLE shop.orders AS SELECT 9 AS id, 'Bern' AS city")
    found = versions(shop)
    assert [(v["action"], v["rows"]) for v in found] == [
        ("replace", 1), ("delete", 2), ("update", 3), ("insert", 3), ("create", 2)
    ]  # fmt: skip
    assert {v["person"] for v in found} == {"Ada"}
    old = shop.get(f"{ORDERS}/versions/{found[3]['id']}").json()
    assert old["row_count"] == 3 and sorted(old["sample"])[0] == ["1", "Paris"]
    assert rows(shop, f"SELECT count(*) FROM shop.orders AT (VERSION => {found[3]['id']})") == [["3"]]


def test_restore(shop):
    run(shop, "DELETE FROM shop.orders")
    first = versions(shop)[-1]
    assert shop.post(f"{ORDERS}/versions/{first['id']}/restore").status_code == 204
    assert rows(shop, "SELECT id FROM shop.orders ORDER BY id") == [["1"], ["2"]]
    newest = versions(shop)[0]
    assert (newest["action"], newest["detail"], newest["rows"]) == ("restore", first["at"], 2)
    refused = shop.post(f"{ORDERS}/versions/{newest['id']}/restore")
    assert refused.status_code == 409
    assert shop.post(f"{ORDERS}/versions/123/restore").status_code == 404
    assert shop.get(f"{ORDERS}/versions/123").status_code == 404


def test_other_columns(shop):
    """The history goes on when the table gets other columns."""
    run(
        shop,
        "CREATE OR REPLACE TABLE shop.orders AS SELECT 'x' AS city, 1.5 AS price, DATE '2026-01-01' AS day",
    )
    assert rows(shop, "SELECT * FROM shop.orders") == [["x", "1.5", "2026-01-01"]]
    assert [v["action"] for v in versions(shop)] == ["replace", "create"]
    first = versions(shop)[-1]["id"]
    assert [c["name"] for c in shop.get(f"{ORDERS}/versions/{first}").json()["columns"]] == ["id", "city"]
    assert shop.post(f"{ORDERS}/versions/{first}/restore").status_code == 204
    assert rows(shop, "SELECT * FROM shop.orders ORDER BY id") == [["1", "Paris"], ["2", "Rome"]]
    run(shop, "INSERT INTO shop.orders VALUES (3, 'Oslo')")
    assert [v["rows"] for v in versions(shop)] == [3, 2, 1, 2]


def test_columns_of_any_kind(shop):
    """Also kinds of columns that the storage has to change, or that a table can't get later."""
    for select in (
        "SELECT 1::TINYINT AS a, 2::HUGEINT AS b, 3::UBIGINT AS c",
        "SELECT [1, 2] AS a, {'x': 1, 'y': 'z'} AS b, MAP {'k': 1} AS c",
        "SELECT TIME '10:00' AS a, now() AS b, 'x'::BLOB AS c, uuid() AS d",
        "SELECT INTERVAL 1 DAY AS a",
        "SELECT 1::TINYINT AS a, 2::HUGEINT AS b, 3::UBIGINT AS c",
    ):
        result = shop.post(
            "/api/runs",
            json={"id": str(uuid.uuid4()), "sql": f"CREATE OR REPLACE TABLE shop.orders AS {select}"},
        ).json()
        fresh = shop.post(
            "/api/runs",
            json={"id": str(uuid.uuid4()), "sql": f"CREATE TABLE shop.t{uuid.uuid4().hex} AS {select}"},
        ).json()
        # Whatever a new table can have, a table that is there can get too.
        assert result["status"] == fresh["status"], (select, result["error"], fresh["error"])
        if result["status"] == "done":
            assert len(rows(shop, "SELECT * FROM shop.orders")) == 1


def test_rights(shop, person):
    first = versions(shop)[-1]["id"]
    run(shop, "DELETE FROM shop.orders")
    reader = person("eva", "editor")
    assert reader.get(f"{ORDERS}/versions").status_code == 404
    shop.put("/api/schemas/shop/access", json={"everyone": "read", "people": []})
    assert len(versions(reader)) == 2
    assert reader.get(f"{ORDERS}/versions/{first}").status_code == 200
    assert reader.post(f"{ORDERS}/versions/{first}/restore").status_code == 403
    assert reader.get("/api/table-history/settings").status_code == 403


def test_not_sure_who(shop):
    """When two people change a table at the same time, no name is better than a wrong one."""
    me = shop.get("/api/me").json()
    with noted(app.state, me, "shop", "orders", "insert"):
        run(shop, "INSERT INTO shop.orders VALUES (3, 'Oslo')")
    newest = versions(shop)[0]
    assert (newest["action"], newest["person"]) == ("insert", None)


def test_a_new_table_has_no_old_history(shop):
    shop.delete(ORDERS)
    run(shop, "CREATE TABLE shop.orders AS SELECT 5 AS id")
    assert len(versions(shop)) == 1


def test_forget_old_versions(shop):
    run(shop, "INSERT INTO shop.orders VALUES (3, 'Oslo')")
    run(shop, "DELETE FROM shop.orders WHERE id = 1")
    run(shop, "UPDATE shop.orders SET city = 'Lyon' WHERE id = 2")
    lake = app.state.lake
    now = rows(shop, "SELECT * FROM shop.orders ORDER BY id")
    lake.forget_versions("shop", "orders", datetime.now(UTC) - timedelta(days=1), datetime.now(UTC))
    assert len(versions(shop)) == 4
    middle = versions(shop)[1]
    time.sleep(1.1)
    run(shop, "CREATE OR REPLACE TABLE shop.orders AS SELECT 7 AS id, 'Bern' AS city")

    def files():
        found = lake.s3.list_objects_v2(Bucket="lake", Prefix="shop/orders-")["Contents"]
        return [f["Key"] for f in found if "/data/" in f["Key"]]

    many = len(files())
    assert app.state.lake.join_files("shop", "orders") and not app.state.lake.join_files("shop", "orders")
    assert [v["action"] for v in versions(shop)][:2] == ["replace", "update"]
    many += 1
    # Too young to be sure that nothing needs them.
    lake.forget_versions(
        "shop", "orders", datetime.now(UTC) + timedelta(days=1), datetime(2020, 1, 1, tzinfo=UTC)
    )
    assert len(files()) == many
    assert [(v["action"], v["rows"]) for v in versions(shop)] == [("tidy", 1)]
    assert shop.get(f"{ORDERS}/versions/{middle['id']}").status_code == 404
    lake.forget_versions(
        "shop", "orders", datetime.now(UTC) + timedelta(days=1), datetime.now(UTC) + timedelta(days=1)
    )
    assert len(files()) == 1
    assert rows(shop, "SELECT * FROM shop.orders") == [["7", "Bern"]]
    assert now != [["7", "Bern"]]
    run(shop, "INSERT INTO shop.orders VALUES (8, 'Oslo')")
    assert len(rows(shop, "SELECT * FROM shop.orders")) == 2


def test_forgetting_keeps_what_the_others_need(shop):
    """An old file can still hold rows of a version that stays."""
    run(shop, "INSERT INTO shop.orders VALUES (3, 'Oslo')")
    run(shop, "DELETE FROM shop.orders WHERE id = 1")
    time.sleep(1.1)
    cut = datetime.now(UTC)
    run(shop, "UPDATE shop.orders SET city = 'Lyon' WHERE id = 2")
    run(shop, "INSERT INTO shop.orders VALUES (4, 'Bonn')")
    keep = versions(shop)[:2]
    before = [shop.get(f"{ORDERS}/versions/{v['id']}").json() for v in keep]
    app.state.lake.forget_versions("shop", "orders", cut, datetime.now(UTC) + timedelta(days=1))
    assert versions(shop) == keep, cut
    after = [shop.get(f"{ORDERS}/versions/{v['id']}").json() for v in keep]
    assert [sorted(v["sample"]) for v in after] == [sorted(v["sample"]) for v in before]


def test_only_when_an_admin_wants_it(shop):
    tidying = Tidying(app.state)
    assert tidying._due() is None
    with app.state.pool.connection() as db:
        db.execute("UPDATE history_settings SET tidied_at = now() - interval '25 hours'")
    place = "/api/table-history/settings"
    assert shop.put(place, json={"keep_days": 0}).status_code == 422
    assert shop.put(place, json={"keep_days": 30}).status_code == 204
    assert shop.get(place).json() == {"keep_days": 30}
    assert tidying._due() == {"keep_days": 30}
    assert tidying._due() is None
    run(shop, "INSERT INTO shop.orders VALUES (3, 'Oslo')")
    tidying.tidy(30)
    assert len(versions(shop)) == 2


def test_joining_files_changes_nothing_else(shop):
    lake = app.state.lake
    assert not lake.join_files("shop", "orders")
    run(shop, "UPDATE shop.orders SET city = 'Lyon' WHERE id = 1")
    before, seen, version = (
        versions(shop),
        rows(shop, "FROM shop.orders ORDER BY id"),
        lake.version("shop", "orders"),
    )
    assert lake.join_files("shop", "orders")
    assert versions(shop) == before and lake.version("shop", "orders") == version
    assert rows(shop, "FROM shop.orders ORDER BY id") == seen
    assert shop.post(f"{ORDERS}/versions/{before[-1]['id']}/restore").status_code == 204
    assert rows(shop, "FROM shop.orders ORDER BY id") == [["1", "Paris"], ["2", "Rome"]]
