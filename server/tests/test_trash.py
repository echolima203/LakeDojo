"""Deleted tables and items can come back, and items keep their earlier texts."""

import pytest

from lakedojo import trash
from lakedojo.main import app

from .test_catalog import make_schema, make_table
from .test_databricks_sql import ORDERS, error, rows

TABLE = "/api/schemas/sales/tables/orders"


@pytest.fixture
def shop(admin):
    make_schema(admin, "sales")
    make_table(admin, "sales", "orders", ORDERS)
    return admin


def thrown(client):
    return client.get("/api/trash").json()


def save(client, name="q", content="SELECT 1", kind="query"):
    return client.post("/api/items", json={"kind": kind, "name": name, "content": content}).json()


def change(client, item, content):
    now = client.get(f"/api/items/{item['id']}").json()["version"]
    return client.patch(f"/api/items/{item['id']}", json={"version": now, "content": content}).json()


def older(minutes):
    """As if everything had happened longer ago."""
    with app.state.pool.connection() as db:
        for table, column in [
            ("item_versions", "began_at"),
            ("items", "deleted_at"),
            ("table_trash", "deleted_at"),
        ]:
            db.execute(f"UPDATE {table} SET {column} = {column} - make_interval(mins => %s)", [minutes])


def test_a_table_comes_back_with_its_past(shop):
    shop.patch(TABLE, json={"description": "All of them"})
    rows(shop, "DELETE FROM sales.orders WHERE id = 1")
    before = shop.get(f"{TABLE}/versions").json()["versions"]
    assert shop.delete(TABLE).status_code == 204
    assert shop.get(TABLE).status_code == 404
    assert rows(shop, "SHOW TABLES IN sales") == []
    [found] = thrown(shop)["tables"]
    assert (found["schema"], found["name"], found["deleted_by"], found["is_view"]) == (
        "sales",
        "orders",
        "Ada",
        False,
    )
    # Not even with its hidden name.
    assert "no table called" in error(shop, f'SELECT * FROM sales."0trash_{found["id"]}"')
    assert "still in the trash" in shop.delete("/api/schemas/sales").json()["detail"]
    assert shop.post(f"/api/trash/tables/{found['id']}/restore", json={}).json()["name"] == "orders"
    page = shop.get(TABLE).json()
    assert (page["row_count"], page["description"]) == (2, "All of them")
    assert shop.get(f"{TABLE}/versions").json()["versions"] == before
    assert thrown(shop)["tables"] == []


def test_drop_and_undrop(shop):
    rows(shop, "DROP TABLE sales.orders")
    rows(shop, "CREATE TABLE sales.orders AS SELECT 1 AS other")
    assert "another table or view called orders" in error(shop, "UNDROP TABLE sales.orders")
    [found] = thrown(shop)["tables"]
    again = shop.post(f"/api/trash/tables/{found['id']}/restore", json={})
    assert again.status_code == 409
    shop.post(f"/api/trash/tables/{found['id']}/restore", json={"name": "old_orders"}).raise_for_status()
    assert rows(shop, "SELECT count(*) FROM sales.old_orders") == [["3"]]
    # The one that was deleted last comes back.
    rows(
        shop,
        "DROP TABLE sales.orders; CREATE TABLE sales.orders AS SELECT 2 AS other; DROP TABLE sales.orders",
    )
    rows(shop, "UNDROP TABLE sales.orders")
    assert rows(shop, "SELECT * FROM sales.orders") == [["2"]]
    assert "in the trash" in error(shop, "UNDROP TABLE sales.nope")


def test_a_view_comes_back(shop):
    rows(
        shop,
        "CREATE VIEW sales.big (number) AS SELECT id FROM sales.orders WHERE id > 1; DROP VIEW sales.big",
    )
    assert thrown(shop)["tables"][0]["is_view"]
    rows(shop, "UNDROP TABLE sales.big")
    assert rows(shop, "SELECT number FROM sales.big ORDER BY 1") == [["2"], ["3"]]


def test_only_who_may_change_the_schema(shop, person):
    bob, vic = person("bob", "editor"), person("vic", "viewer")
    shop.delete(TABLE)
    [found] = thrown(shop)["tables"]
    for client in (bob, vic):
        assert thrown(client)["tables"] == []
        assert client.post(f"/api/trash/tables/{found['id']}/restore", json={}).status_code == 404
        assert client.delete(f"/api/trash/tables/{found['id']}").status_code == 404
    shop.put("/api/schemas/sales/access", json={"everyone": "write", "people": []}).raise_for_status()
    assert thrown(vic)["tables"] == []
    assert bob.post(f"/api/trash/tables/{found['id']}/restore", json={}).status_code == 200


def test_for_good(shop):
    shop.delete(TABLE)
    [found] = thrown(shop)["tables"]
    assert shop.delete(f"/api/trash/tables/{found['id']}").status_code == 204
    assert app.state.lake.tables("sales", trash=True) == []
    assert shop.delete("/api/schemas/sales").status_code == 204


def test_items(shop, person):
    bob = person("bob", "editor")
    item = save(shop)
    shop.put(f"/api/items/{item['id']}/access", json={"everyone": "write", "people": []}).raise_for_status()
    assert shop.delete(f"/api/items/{item['id']}").status_code == 204
    for client in (shop, bob):
        assert client.get(f"/api/items/{item['id']}").status_code == 404
        assert client.get("/api/items").json() == []
    assert thrown(bob)["items"] == []
    assert bob.post(f"/api/trash/items/{item['id']}/restore").status_code == 404
    [found] = thrown(shop)["items"]
    assert (found["name"], found["kind"]) == ("q", "query")
    assert shop.post(f"/api/trash/items/{item['id']}/restore").status_code == 204
    assert bob.get(f"/api/items/{item['id']}").json()["content"] == "SELECT 1"
    shop.delete(f"/api/items/{item['id']}")
    assert shop.delete(f"/api/trash/items/{item['id']}").status_code == 204
    assert thrown(shop)["items"] == []


def test_the_folder_can_go(shop):
    folder = shop.post("/api/folders", json={"name": "f"}).json()
    item = save(shop)
    shop.put(f"/api/items/{item['id']}/folder", json={"folder_id": folder["id"]}).raise_for_status()
    shop.delete(f"/api/items/{item['id']}")
    assert shop.delete(f"/api/folders/{folder['id']}").status_code == 204
    shop.post(f"/api/trash/items/{item['id']}/restore").raise_for_status()
    assert shop.get(f"/api/items/{item['id']}").json()["folder_id"] is None


def test_after_a_month(shop):
    item = save(shop)
    shop.delete(f"/api/items/{item['id']}")
    shop.delete(TABLE)
    trash.empty_old(app.state)
    assert len(thrown(shop)["items"]) == len(thrown(shop)["tables"]) == 1
    older(31 * 24 * 60)
    trash.empty_old(app.state)
    assert thrown(shop) == {"days": 30, "items": [], "tables": []}
    assert app.state.lake.tables("sales", trash=True) == []


def test_earlier_texts(shop, person):
    item = save(shop, content="SELECT 1")
    versions = f"/api/items/{item['id']}/versions"
    assert shop.get(versions).json() == []
    older(20)
    change(shop, item, "SELECT 1, 2")
    change(shop, item, "SELECT 1, 2, 3")  # soon after, so together with the one before
    change(shop, item, "")  # but a text that is gone is worth a version
    assert [row["size"] for row in shop.get(versions).json()] == [0, 14, 8]
    middle = shop.get(versions).json()[1]
    assert shop.get(f"{versions}/{middle['version']}").json()["content"] == "SELECT 1, 2, 3"
    back = shop.post(f"{versions}/{middle['version']}/restore").json()
    assert back["content"] == "SELECT 1, 2, 3"
    assert [row["size"] for row in shop.get(versions).json()] == [14, 0, 14, 8]
    assert shop.get(versions).json()[0]["version"] == back["version"]
    # Who may only read can look, and not go back.
    bob = person("bob", "editor")
    assert bob.get(versions).status_code == 404
    shop.put(f"/api/items/{item['id']}/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert len(bob.get(versions).json()) == 4
    assert bob.post(f"{versions}/{middle['version']}/restore").status_code == 403


def test_texts_of_two_people_and_not_too_many(shop, person):
    bob = person("bob", "editor")
    item = save(shop, content="0")
    shop.put(f"/api/items/{item['id']}/access", json={"everyone": "write", "people": []}).raise_for_status()
    change(shop, item, "1")
    change(bob, item, "2")
    versions = shop.get(f"/api/items/{item['id']}/versions").json()
    assert [row["person"] for row in versions] == ["Bob", "Ada", "Ada"]
    for number in range(110):
        change([shop, bob][number % 2], item, f"{number} more")
    assert len(shop.get(f"/api/items/{item['id']}/versions").json()) == 100
