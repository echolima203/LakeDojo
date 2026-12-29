import json

import pytest

from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.statement import understand

from .test_catalog import make_schema, make_table
from .test_connections import sql

NAMES = 'SELECT "Full name" FROM sales.people'
BY_NAME = 'SELECT "Full name", 1 AS n FROM sales.people WHERE $who IS NULL OR "Full name" = $who ORDER BY 1'


def dashboard(client, *queries, filters=(), **extra):
    widgets = [
        {"id": f"w{i}", "type": "table", "title": f"No {i}", "sql": query} for i, query in enumerate(queries)
    ]
    content = json.dumps({"widgets": widgets, "filters": list(filters), **extra})
    return client.post("/api/items", json={"kind": "dashboard", "name": "Sales", "content": content})


def result(client, board, widget="w0", **more):
    reply = client.post(f"/api/dashboards/{board}/results", json={"widget": widget, **more})
    assert reply.status_code == 200, reply.text
    return reply.json()


@pytest.fixture
def board(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    choice = {"name": "who", "label": "Person", "type": "choice", "sql": NAMES}
    period = "SELECT count(*) FROM sales.people WHERE joined BETWEEN $d_from AND $d_to"
    reply = dashboard(
        admin,
        BY_NAME,
        period,
        "DROP TABLE sales.people",
        "SELECT nothing FROM sales.people",
        filters=[choice],
    )
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def test_parameters_are_found():
    assert understand("SELECT $a, (SELECT max(x) FROM s.t WHERE y = $b_c)").params == {"a", "b_c"}
    assert understand("SELECT 'costs $a' -- $b").params == set()


def test_filters(admin, board):
    assert [row[0] for row in result(admin, board)["rows"]] == ["Ann", "Bo, Jr"]
    assert result(admin, board, values={"who": "Bo, Jr", "unused": "x"})["rows"] == [["Bo, Jr", "1"]]
    assert result(admin, board, values={"who": "' OR 1=1 --"})["rows"] == []
    choices = admin.post(f"/api/dashboards/{board}/results", json={"filter": "who"}).json()
    assert len(choices["rows"]) == 2
    dates = {"d_from": "2026-01-01", "d_to": "9999-12-31"}
    assert result(admin, board, "w1", values=dates)["rows"] == [["1"]]
    tried = {"id": "00000000-0000-0000-0000-000000000001", "values": {"d": "2026-01-01"}}
    tried["sql"] = "SELECT count(*) FROM sales.people WHERE joined < $d"
    assert admin.post("/api/runs", json=tried).json()["rows"] == [["1"]]
    assert "$x needs a value" in sql(admin, "SELECT $x")["error"]
    assert "only work in a SELECT" in admin.post(
        "/api/runs",
        json={"id": "00000000-0000-0000-0000-000000000002", "sql": "DELETE FROM sales.people WHERE id = $d",
              "values": {"d": "Ann"}},
    ).json()["error"]  # fmt: skip


def test_results_are_saved(admin, board):
    first = result(admin, board)
    sql(admin, "DELETE FROM sales.people WHERE id = 1")
    assert result(admin, board)["rows"] == first["rows"] and len(first["rows"]) == 2
    assert len(result(admin, board, values={"who": "Ann"})["rows"]) == 0
    fresh = result(admin, board, refresh=True)
    assert len(fresh["rows"]) == 1 and fresh["saved_at"] > first["saved_at"]
    assert len(result(admin, board)["rows"]) == 1
    sql(admin, "DELETE FROM sales.people WHERE true")
    with app.state.pool.connection() as db:
        db.execute("UPDATE dashboard_results SET saved_at = now() - interval '2 hours'")
    assert result(admin, board)["rows"] == []
    assert admin.get("/api/runs").json()[0]["sql"].startswith("DELETE")


def test_only_reads_and_shows_errors(admin, board):
    assert "only read" in result(admin, board, "w2")["error"]
    assert result(admin, board, "w3")["status"] == "failed"
    assert admin.post(f"/api/dashboards/{board}/results", json={"widget": "gone"}).status_code == 404
    assert len(admin.get("/api/schemas/sales").json()["tables"]) == 1


def test_people_need_their_own_access(admin, board, person):
    vic = person("vic", "viewer")
    assert vic.post(f"/api/dashboards/{board}/results", json={"widget": "w0"}).status_code == 404
    admin.put(f"/api/items/{board}/access", json={"everyone": "read", "people": []}).raise_for_status()
    result(admin, board)  # now it is saved
    refused = result(vic, board)
    assert "don't have access" in refused["error"] and refused["rows"] == []
    admin.put("/api/schemas/sales/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert len(result(vic, board)["rows"]) == 2


def test_content_is_checked(admin, board):
    assert dashboard(admin, extra=1).status_code == 201
    wrong = [{"name": "A b", "label": "", "type": "text"}, {"name": "a", "label": "", "type": "other"}]
    for one in wrong:
        assert dashboard(admin, filters=[one]).status_code == 422
    body = {"name": "Nightly", "steps": [board], "schedule": None, "zone": "Europe/Paris"}
    assert "not Sales" in admin.post("/api/jobs", json=body).json()["detail"]
    with pytest.raises(LakeError):
        understand("")


def test_a_widget_made_from_fields(admin):
    """The app writes the SQL, and keeps what was chosen beside it."""
    choice = {
        "table": ["crm", "public", "orders"],
        "group": "day",
        "step": "month",
        "values": [{"how": "sum", "column": "price"}, {"how": "count", "column": ""}],
        "filters": [{"name": "city", "type": "choice", "column": "city"}],
    }
    widget = {"id": "a1", "type": "bar", "title": "Sales", "sql": "SELECT 1 AS n", "choice": choice}

    def save(widget):
        content = json.dumps({"widgets": [widget], "filters": []})
        return admin.post("/api/items", json={"kind": "dashboard", "name": "D", "content": content})

    assert json.loads(save(widget).json()["content"])["widgets"][0]["choice"] == choice
    assert save(widget | {"choice": None}).status_code == 201
    assert save(widget | {"choice": choice | {"values": [{"how": "drop", "column": "x"}]}}).status_code == 422
    assert save(widget | {"choice": choice | {"table": ["orders"]}}).status_code == 422
