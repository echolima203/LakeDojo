import pytest

from lakedojo.metrics import MAX_METRICS

from . import test_connections
from .fake_claude import say
from .test_catalog import make_schema, make_table
from .test_shifu import answer, set_up
from .test_shifu_skills import SALES, system

crm, other_database = test_connections.crm, test_connections.other_database

REVENUE = {
    "name": "Revenue",
    "also": "turnover",
    "meaning": "All sales without small ones",
    "sql": "SELECT sum(amount) AS revenue FROM shop.sales WHERE amount > 100",
}


@pytest.fixture
def shop(admin):
    make_schema(admin, "shop")
    make_table(admin, "shop", "sales", SALES)
    return admin


def add(client, **changes):
    return client.post("/api/metrics", json=REVENUE | changes)


def test_only_admins_write_them(shop, person):
    made = add(shop)
    assert made.status_code == 201 and float(made.json()["value"]) == 4200.5
    ed = person("ed", "editor")
    path = f"/api/metrics/{made.json()['id']}"
    assert add(ed, name="Other").status_code == 403
    assert ed.put(path, json=REVENUE).status_code == 403
    assert ed.delete(path).status_code == 403
    assert add(shop, name="REVENUE").status_code == 409
    assert shop.put(path, json=REVENUE | {"name": "Net revenue"}).status_code == 200
    assert [m["name"] for m in shop.get("/api/metrics").json()] == ["Net revenue"]
    assert {"kind": "metric", "id": made.json()["id"], "name": "Net revenue"} in shop.get("/api/names").json()
    assert shop.delete(path).status_code == 204
    assert shop.put(path, json=REVENUE).status_code == 404


@pytest.mark.parametrize(
    "sql, says",
    [
        ("DROP TABLE shop.sales", "needs a SELECT"),
        ("SELECT 1", "reads no table"),
        ("SELECT sum(nope) FROM shop.sales", "doesn't work"),
        ("SELECT sum(amount) FROM shop.sales WHERE city = $city", "parameters"),
    ],
)
def test_it_has_to_work(shop, sql, says):
    refused = add(shop, sql=sql)
    assert refused.status_code == 422 and says in refused.json()["detail"]
    assert shop.get("/api/metrics").json() == []


def test_not_too_many(shop, monkeypatch):
    monkeypatch.setattr("lakedojo.metrics.MAX_METRICS", 1)
    assert MAX_METRICS > 1 and add(shop).status_code == 201
    assert add(shop, name="Second").status_code == 409


def test_hidden_without_the_tables(shop, crm, person):
    add(shop)
    add(shop, name="Orders", sql="SELECT count(*) FROM crm.public.orders")
    add(shop, name="Inside", sql="SELECT * FROM remote_query('crm', 'SELECT count(*) FROM orders')")
    assert len(shop.get("/api/metrics").json()) == 3
    ed = person("ed", "editor")
    assert ed.get("/api/metrics").json() == []
    assert "metric" not in {n["kind"] for n in ed.get("/api/names").json()}
    shop.put("/api/schemas/shop/access", json={"everyone": "read", "people": []})
    assert [m["name"] for m in ed.get("/api/metrics").json()] == ["Revenue"]


def test_shifu_gets_them(shop, claude, person):
    set_up(shop)
    make_table(shop, "shop", "other", SALES)
    add(shop)
    claude.script = [[say("Hello")] for _ in range(4)]
    answer(shop, "Turnover?")
    assert '<metric name="Revenue" also="turnover">' in system(claude) and REVENUE["sql"] in system(claude)
    answer(shop, "Turnover?", tables=[["shop", "sales"]])
    assert '<metric name="Revenue"' in system(claude)
    for asker, chosen in ((shop, [["shop", "other"]]), (person("ed", "editor"), [])):
        answer(asker, "Turnover?", tables=chosen)
        assert '<metric name="Revenue"' not in system(claude)
