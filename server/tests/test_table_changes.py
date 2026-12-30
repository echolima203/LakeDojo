import json

import pytest

from .fake_claude import call, say
from .test_catalog import make_schema, make_table
from .test_connections import sql
from .test_shifu import answer, set_up, tool_results

SALES = b"id,city,amount\n1,Metz,10\n2,Lyon,20\n3,Lyon,30\n"


@pytest.fixture
def shop(admin, claude):
    set_up(admin)
    make_schema(admin, "shop")
    make_table(admin, "shop", "sales", SALES)
    return admin


def propose(client, claude, statement: str, **extra) -> tuple[dict | None, str, str, int]:
    """The proposal, its address, what Claude heard, and the chat."""
    claude.script = [[call("propose_table_change", title="Because", sql=statement)], [say("Look at it.")]]
    chat, events = answer(client, "Do it", **extra)
    heard = tool_results(claude)[0]["content"]
    question = client.get(f"/api/shifu/chats/{chat}").json()["questions"][-1]["id"]
    change = next((e for e in events if e["type"] == "change"), None)
    return change, f"/api/shifu/questions/{question}/changes/{change and change['id']}", heard, chat


def accept(client, change, place):
    return client.post(f"{place}/accept", json={"version": change["version"]})


def rows(client, table="shop.sales"):
    return sql(client, f"SELECT * FROM {table} ORDER BY ALL")["rows"]


ALL = [["1", "Metz", "10"], ["2", "Lyon", "20"], ["3", "Lyon", "30"]]


def test_create_and_undo(shop, claude):
    statement = "CREATE TABLE shop.cities AS SELECT city, sum(amount) AS total FROM shop.sales GROUP BY ALL"
    change, place, heard, chat = propose(shop, claude, statement)
    assert {k: change[k] for k in ("kind", "table", "affected", "total", "can_undo", "state")} == {
        "kind": "create", "table": "shop.cities", "affected": 2, "total": None, "can_undo": True,
        "state": "open",
    }  # fmt: skip
    assert len(change["rows"]) == 2 and [c["name"] for c in change["columns"]] == ["city", "total"]
    # Nothing has happened, and Claude did not see the values.
    assert "Nothing has changed yet" in heard and "Lyon" not in json.dumps(claude.requests)
    assert "cities" not in shop.get("/api/schemas/shop").text
    done = accept(shop, change, place)
    assert done.status_code == 200 and done.json()["state"] == "done"
    assert rows(shop, "shop.cities") == [["Lyon", "50"], ["Metz", "10"]]
    assert accept(shop, change, place).status_code == 409
    # It is in the person's history, and Claude hears of it with the next question.
    assert shop.get("/api/runs").json()[1]["sql"] == statement
    claude.script = [[say("Good.")]]
    answer(shop, "Thanks", chat_id=chat)
    assert "create shop.cities: accepted, so it was run" in json.dumps(claude.requests[-1])
    assert "in these schemas: shop." in json.dumps(claude.requests[-1])
    assert shop.post(f"{place}/undo").json()["state"] == "undone"
    assert "cities" not in shop.get("/api/schemas/shop").text
    assert shop.post(f"{place}/undo").status_code == 409


@pytest.mark.parametrize(
    ("statement", "affected", "shown", "after"),
    [
        ("DELETE FROM shop.sales WHERE city = 'Lyon'", 2, ALL[1:], ALL[:1]),
        ("DELETE FROM shop.sales", 3, ALL, []),
        ("UPDATE shop.sales SET amount = 0 WHERE id = 3;", 1, ALL[2:], [*ALL[:2], ["3", "Lyon", "0"]]),
        (
            "UPDATE shop.sales SET city = (SELECT max(city) FROM shop.sales WHERE id < 3) -- all",
            3,
            ALL,
            [[a, "Metz", c] for a, _, c in ALL],
        ),
        (
            "UPDATE shop.sales SET amount = o.n FROM (SELECT 1 AS k, 5 AS n) o WHERE id = o.k",
            1,
            ALL[:1],
            [["1", "Metz", "5"], *ALL[1:]],
        ),
        (
            "INSERT INTO shop.sales (city, id, amount) VALUES ('Brest', 4, 40)",
            1,
            [["Brest", "4", "40"]],
            [*ALL, ["4", "Brest", "40"]],
        ),
        ("CREATE OR REPLACE TABLE shop.sales AS SELECT * FROM shop.sales WHERE id = 1", 1, ALL[:1], ALL[:1]),
    ],
)
def test_change_and_undo(shop, claude, statement, affected, shown, after):
    change, place, *_ = propose(shop, claude, statement)
    assert (change["affected"], change["total"], change["can_undo"]) == (affected, 3, True)
    assert sorted(change["rows"]) == shown and rows(shop) == ALL
    if change["kind"] == "insert":
        assert [c["name"] for c in change["columns"]] == ["city", "id", "amount"]
    assert accept(shop, change, place).json()["state"] == "done"
    assert rows(shop) == after
    assert shop.post(f"{place}/undo").json()["state"] == "undone"
    assert rows(shop) == ALL


def test_other_columns_can_be_undone(shop, claude):
    change, place, *_ = propose(shop, claude, "CREATE OR REPLACE TABLE shop.sales AS SELECT 1 AS other")
    assert change["kind"] == "replace" and change["can_undo"] is True
    assert accept(shop, change, place).json()["state"] == "done"
    assert shop.post(f"{place}/undo").json()["state"] == "undone"
    assert rows(shop) == ALL


def test_a_deleted_table_comes_back(shop, claude):
    change, place, *_ = propose(shop, claude, "DROP TABLE shop.sales")
    assert (change["affected"], change["can_undo"]) == (3, True)
    assert accept(shop, change, place).json()["state"] == "done"
    assert "sales" not in [table["name"] for table in shop.get("/api/schemas/shop").json()["tables"]]
    assert shop.post(f"{place}/undo").json()["state"] == "undone"
    assert len(rows(shop)) == 3
    assert shop.post(f"{place}/undo").status_code == 409


def test_the_numbers_are_still_true(shop, claude):
    change, place, *_ = propose(shop, claude, "DELETE FROM shop.sales WHERE amount > 15")
    sql(shop, "INSERT INTO shop.sales VALUES (4, 'Brest', 40)")
    assert accept(shop, change, place).status_code == 412
    # Saying that you saw the new version, without having looked, does not help.
    newest = shop.post(f"{place}/look").json()
    assert (newest["affected"], newest["total"]) == (3, 4)
    assert accept(shop, change, place).status_code == 412 and len(rows(shop)) == 4
    assert accept(shop, newest, place).json()["state"] == "done"
    # Someone else's work after it is not lost by going back.
    sql(shop, "INSERT INTO shop.sales VALUES (5, 'Nancy', 50)")
    refused = shop.post(f"{place}/undo")
    assert refused.status_code == 409 and "changed again" in refused.json()["detail"]
    assert len(rows(shop)) == 2


def test_only_what_the_person_may_do(shop, person, claude):
    vi = person("vi", "viewer")
    shop.put("/api/schemas/shop/access", json={"everyone": "read", "people": []}).raise_for_status()
    change, _, heard, _ = propose(vi, claude, "DELETE FROM shop.sales")
    assert change is None and "right to write" in heard
    assert "can't make or change tables" in json.dumps(claude.requests[-1])
    # Someone else's proposal does not exist for you.
    change, place, *_ = propose(shop, claude, "DELETE FROM shop.sales")
    assert accept(vi, change, place).status_code == 404 and vi.post(f"{place}/look").status_code == 404
    # The rights of the moment count.
    ed = person("ed", "editor")
    everyone = lambda level: shop.put("/api/schemas/shop/access", json={"everyone": level, "people": []})  # noqa: E731
    everyone("write")
    change, place, *_ = propose(ed, claude, "DELETE FROM shop.sales")
    everyone("read")
    assert accept(ed, change, place).status_code == 409 and rows(shop) == ALL


def test_wrong_proposals_go_back_to_claude(shop, claude):
    make_table(shop, "shop", "secret", SALES)
    for statement, expected in (
        ("SELECT 1", "Use run_sql"),
        ("DELETE FROM shop.sales; DROP TABLE shop.sales", "one statement"),
        ("CREATE TABLE shop.sales AS SELECT 1 AS a", "already a table called sales"),
        ("UPDATE shop.sales SET town = 'x'", "town"),
        ("INSERT INTO shop.sales VALUES (1)", "3 columns"),
        ("DROP TABLE shop.nothing", "no table called nothing"),
        ("CREATE TABLE nowhere.a AS SELECT 1 AS a", "does not exist"),
        ("DROP TABLE shop.secret", "Not among the tables"),
        ("CREATE TABLE shop.b AS SELECT * FROM shop.secret", "Not among the tables"),
        ("CREATE TABLE shop.b AS SELECT * FROM remote_query('a', 'b')", "not a connected database"),
        ("ALTER TABLE shop.sales ADD COLUMN a INT", "A proposal is one"),
    ):
        change, _, heard, _ = propose(shop, claude, statement, tables=[["shop", "sales"]])
        assert change is None and expected in heard, (statement, heard)
    assert rows(shop) == ALL
