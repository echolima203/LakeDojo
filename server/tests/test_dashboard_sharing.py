"""Dashboards that people see with the owner's access, and that go out by email."""

import json

import pytest

from lakedojo.dashboard_content import Dashboard
from lakedojo.dashboard_letter import values_of, write
from lakedojo.main import app

from .test_alerts import mails, set_mail, until  # noqa: F401
from .test_catalog import make_schema, make_table
from .test_dashboards import dashboard, result

COUNT = "SELECT count(*) AS people FROM sales.people"
NAMES = 'SELECT "Full name" FROM sales.people ORDER BY 1'
DAILY = {"schedule": {"every": "day", "time": "08:00"}, "zone": "Europe/Paris"}


@pytest.fixture
def board(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    made = dashboard(admin, COUNT).json()["id"]
    admin.put(f"/api/items/{made}/access", json={"everyone": "write", "people": []}).raise_for_status()
    return made


def share(admin, board, on=True, **more):
    return admin.put(f"/api/dashboards/{board}/sharing", json={"on": on, **more})


def change(client, board, *queries):
    item = client.get(f"/api/items/{board}").json()
    widgets = [{"id": f"w{i}", "type": "table", "title": f"No {i}", "sql": q} for i, q in enumerate(queries)]
    content = json.dumps({"widgets": widgets, "filters": []})
    reply = client.patch(f"/api/items/{board}", json={"version": item["version"], "content": content})
    assert reply.status_code == 200, reply.text


def test_with_the_access_of_the_owner(admin, board, person):
    vic = person("vic", "viewer")
    assert "don't have access" in result(vic, board)["error"]
    assert share(vic, board).status_code == 403
    share(admin, board).raise_for_status()
    assert result(vic, board)["rows"] == [["2"]]
    # Only what is on the dashboard, and only there.
    assert vic.get("/api/schemas/sales/tables/people").status_code == 404
    share(admin, board, on=False).raise_for_status()
    assert "don't have access" in result(vic, board)["error"]


def test_nobody_else_reads_through_it(admin, board, person):
    ed, vic = person("ed", "editor"), person("vic", "viewer")
    share(admin, board).raise_for_status()
    change(ed, board, COUNT, NAMES)
    assert result(ed, board)["rows"] == [["2"]]
    assert "don't have access" in result(ed, board, "w1")["error"]
    assert admin.get(f"/api/dashboards/{board}/sharing").json()["waiting"] == ["No 1"]
    # Neither by a later change of the owner, nor by going back to that version.
    change(admin, board, COUNT, NAMES, "SELECT max(id) FROM sales.people")
    assert "don't have access" in result(vic, board, "w1")["error"]
    assert result(vic, board, "w2")["rows"] == [["2"]]
    versions = admin.get(f"/api/items/{board}/versions").json()
    theirs = next(one["version"] for one in versions if one["person"] == "Ed")
    change(admin, board, COUNT)
    admin.post(f"/api/items/{board}/versions/{theirs}/restore").raise_for_status()
    assert "don't have access" in result(vic, board, "w1")["error"]
    # Until the owner approves what is there, and not something newer.
    seen = admin.get(f"/api/items/{board}").json()["version"]
    assert share(admin, board, version=seen - 1).status_code == 409
    share(admin, board, version=seen).raise_for_status()
    assert len(result(vic, board, "w1")["rows"]) == 2


def test_the_owner_loses_access(admin, board, person):
    ed, vic = person("ed", "editor"), person("vic", "viewer")
    admin.put("/api/schemas/sales/access", json={"everyone": "read", "people": []}).raise_for_status()
    own = dashboard(ed, COUNT).json()["id"]
    ed.put(f"/api/items/{own}/access", json={"everyone": "read", "people": []}).raise_for_status()
    share(ed, own).raise_for_status()
    assert result(vic, own)["rows"] == [["2"]]
    admin.put("/api/schemas/sales/access", json={"everyone": None, "people": []}).raise_for_status()
    assert "don't have access" in result(vic, own)["error"]


def test_information_schema_stays_apart(admin, person):
    make_schema(admin)
    make_table(admin).raise_for_status()
    made = dashboard(admin, "SELECT table_name FROM information_schema.tables").json()["id"]
    admin.put(f"/api/items/{made}/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert result(admin, made)["rows"] == [["people"]]
    assert result(person("vic", "viewer"), made)["rows"] == []


# Email


def me(client):
    return client.get("/api/me").json()["id"]


def plan(client, board, *people, **more):
    return client.put(f"/api/dashboards/{board}/mail", json=DAILY | {"people": list(people)} | more)


def html_of(message):
    return message.get_body(("html",)).get_content()


def due(board):
    with app.state.pool.connection() as db:
        db.execute("UPDATE dashboard_mails SET next_run_at = now() WHERE item_id = %s", [board])


def test_send_it_now(admin, board, mails):  # noqa: F811
    zone = {"zone": "Europe/Paris"}
    assert admin.post(f"/api/dashboards/{board}/mail/me", json=zone).status_code == 409
    set_mail(admin).raise_for_status()
    admin.post(f"/api/dashboards/{board}/mail/me", json=zone).raise_for_status()
    [(_, message)] = mails.all
    assert (message["Subject"], message["To"]) == ("Sales", "ada@example.com")
    assert "No 0" in html_of(message) and ">2<" in html_of(message)
    assert f"/dashboards/{board}?workspace=" in message.get_body(("plain",)).get_content()


def test_on_a_schedule_with_the_access_of_each(admin, board, mails, person):  # noqa: F811
    set_mail(admin).raise_for_status()
    vic = person("vic", "viewer")
    plan(admin, board, me(admin), me(vic)).raise_for_status()
    assert admin.get(f"/api/dashboards/{board}/mail").json()["plan"]["next_run_at"]
    assert vic.get(f"/api/dashboards/{board}/mail").json() == {"mail": True, "gets_it": True, "plan": None}
    due(board)
    until(lambda: len(mails.all) == 2)
    by_name = {message["To"]: html_of(message) for _, message in mails.all}
    assert "have access" in by_name["vic@example.com"] and ">2<" not in by_name["vic@example.com"]
    assert ">2<" in by_name["ada@example.com"]
    until(lambda: admin.get(f"/api/dashboards/{board}/mail").json()["plan"]["sent_at"])
    # They can stop it themselves.
    vic.delete(f"/api/dashboards/{board}/mail/me").raise_for_status()
    assert admin.get(f"/api/dashboards/{board}/mail").json()["plan"]["people"] == [me(admin)]


def test_who_can_get_it(admin, board, mails, person):  # noqa: F811
    ed, vic = person("ed", "editor"), person("vic", "viewer")
    set_mail(admin).raise_for_status()
    assert plan(ed, board, me(ed)).status_code == 403
    assert plan(admin, board, 999).status_code == 422
    plan(admin, board, me(admin), me(vic)).raise_for_status()
    admin.put(f"/api/items/{board}/access", json={"everyone": None, "people": []}).raise_for_status()
    assert "Vic can't open" in plan(admin, board, me(vic)).json()["detail"]
    due(board)
    until(lambda: admin.get(f"/api/dashboards/{board}/mail").json()["plan"]["problem"])
    assert [message["To"] for _, message in mails.all] == ["ada@example.com"]
    until(lambda: "Vic can't open" in json.dumps(admin.get("/api/notices").json()))
    # In the trash it is quiet.
    admin.delete(f"/api/items/{board}").raise_for_status()
    due(board)
    assert not until_nothing(mails, 1)


def until_nothing(mails, count):  # noqa: F811
    import time

    time.sleep(0.8)
    return len(mails.all) > count


def test_the_letter():
    def column(name, kind):
        return {"name": name, "type": kind}

    def found(columns, rows, **more):
        return {"status": "done", "error": None, "columns": columns, "rows": rows, "more": False} | more

    board = Dashboard.model_validate(
        {
            "widgets": [
                {"id": "a", "type": "counter", "title": "Total <b>", "sql": "x", "y": ["n"]},
                {"id": "b", "type": "line", "title": "By day", "sql": "x", "x": "d", "y": ["n"]},
                {"id": "c", "type": "table", "title": "All", "sql": "x"},
                {"id": "d", "type": "scatter", "title": "Points", "sql": "x"},
            ],
            "filters": [{"name": "day", "label": "Day", "type": "dates", "preset": "30"}],
        }
    )
    number = column("n", "whole number")
    days = [[f"day {n}", str(n)] for n in range(1, 31)]
    results = [
        found([number], [["12345"]]),
        found([column("d", "text"), number], days),
        found([column("<i>", "text")], [["<script>"]], more=True),
        found([], []),
    ]
    text, html = write("Shop", board, results, "Ann", "http://x/dashboards/1", "Europe/Paris")
    assert "12,345" in html and "Total &lt;b&gt;: " not in html and "Total <b>: 12,345" in text
    assert "<script>" not in html and "&lt;script&gt;" in html and "<b>" not in html
    assert "day 30" in html and "day 10<" not in html and "The last 20 of 30 rows" in html
    assert "width:100%;font-size:0" in html and "last 30 days" in html and "is on the dashboard" in html
    values = values_of(board.filters, "Europe/Paris")
    assert values["day_from"] < values["day_to"]
