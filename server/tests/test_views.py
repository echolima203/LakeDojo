"""Views: they run when they are read, with the rights of the person who made them."""

import json

import psycopg
import pytest

from lakedojo.statement import understand

from . import test_connections
from .fake_claude import call, say
from .test_catalog import make_schema, make_table
from .test_connections import sql
from .test_shifu import answer, set_up, tool_results
from .test_table_changes import accept, propose

crm, other_database = test_connections.crm, test_connections.other_database

SALES = b"id,city,amount\n1,Metz,10\n2,Lyon,20\n3,Lyon,30\n"
BY_CITY = "SELECT city, sum(amount) AS total FROM closed.sales GROUP BY city"


@pytest.fixture
def shop(admin):
    """A schema that only the admin can open, and one for everyone."""
    make_schema(admin, "closed")
    make_schema(admin, "open", everyone="write")
    make_table(admin, "closed", "sales", SALES)
    return admin


def rows(client, query):
    result = sql(client, query)
    assert result["status"] == "done", result["error"]
    return result["rows"]


def error(client, query):
    result = sql(client, query)
    assert result["status"] == "failed"
    return result["error"]


def test_make_read_replace_and_drop(shop):
    made = sql(shop, f"CREATE VIEW open.by_city AS {BY_CITY};")
    assert (made["status"], made["kind"], made["error"]) == ("done", "create_view", None)
    query = "SELECT * FROM open.by_city ORDER BY total"
    assert rows(shop, query) == [["Metz", "10"], ["Lyon", "50"]]
    # It is not a copy.
    rows(shop, "INSERT INTO closed.sales VALUES (4, 'Nice', 5)")
    assert rows(shop, query)[0] == ["Nice", "5"]
    assert "already a view" in error(shop, "CREATE VIEW open.by_city AS SELECT 1 AS a")
    rows(shop, "CREATE OR REPLACE VIEW open.by_city (town, much) AS SELECT city, amount FROM closed.sales")
    assert rows(shop, "SELECT town, much FROM lake.open.by_city WHERE much > 20") == [["Lyon", "30"]]
    # It can be made with OR REPLACE too, and hold another view.
    rows(shop, "CREATE OR REPLACE VIEW open.towns AS SELECT DISTINCT town FROM open.by_city")
    assert rows(shop, "SELECT count(*) FROM open.towns t JOIN open.by_city USING (town)") == [["4"]]
    assert rows(shop, "DESCRIBE open.towns")[0][:2] == ["town", "VARCHAR"]
    assert sql(shop, "DROP VIEW open.by_city")["kind"] == "drop_view"
    assert "no table called by_city" in error(shop, query)
    assert "In the view open.towns" in error(shop, "SELECT * FROM open.towns")


@pytest.mark.parametrize(
    "query",
    [
        "SELECT o.city FROM (SELECT * FROM open.v) o WHERE city = 'Metz'",
        "WITH x AS (SELECT * FROM open.v) SELECT city FROM x WHERE city = 'Metz'",
        "SELECT v.city FROM open.v WHERE v.city = 'Metz'",
        'SELECT city FROM "open" . "v" /* é */ WHERE city IN (SELECT \'Metz\')',
        "SELECT city FROM closed.sales WHERE amount = (SELECT min(amount) FROM open.v)",
    ],
)
def test_wherever_a_table_can_be(shop, query):
    rows(shop, "CREATE VIEW open.v AS SELECT * FROM closed.sales")
    assert rows(shop, query) == [["Metz"]]


def test_changes_can_read_it(shop):
    rows(shop, "CREATE VIEW open.big AS SELECT * FROM closed.sales WHERE amount > 15")
    rows(shop, "CREATE TABLE open.a AS SELECT * FROM open.big")
    rows(shop, "CREATE OR REPLACE TABLE open.a AS SELECT * FROM open.big")
    rows(shop, "INSERT INTO open.a SELECT * FROM open.big")
    rows(shop, "DELETE FROM open.a WHERE id IN (SELECT max(id) FROM open.big)")
    rows(shop, "UPDATE open.a SET amount = (SELECT count(*) FROM open.big)")
    assert rows(shop, "SELECT id, amount FROM open.a") == [["2", "2"], ["2", "2"]]


def test_mistakes(shop):
    rows(shop, "CREATE VIEW open.v AS SELECT * FROM closed.sales")
    for query, said in {
        "CREATE VIEW open.x AS SELECT nope FROM closed.sales": "nope",
        "CREATE VIEW open.x AS SELECT * FROM closed.nope": "no table called nope",
        "CREATE VIEW open.x AS SELECT $a": "Values with a $",
        "CREATE OR REPLACE VIEW open.v AS SELECT * FROM open.v": "read itself",
        "CREATE VIEW open.Big AS SELECT 1 AS a; SELECT nope": "Statement 2 of 2",
        "CREATE VIEW open._x AS SELECT 1 AS a": "in the view name",
        "CREATE VIEW closed.sales AS SELECT 1 AS a": "already a table",
        "CREATE OR REPLACE VIEW closed.sales AS SELECT 1 AS a": "already a table",
        "CREATE TABLE open.v AS SELECT 1 AS a": "already a view",
        "CREATE OR REPLACE TABLE open.v AS SELECT 1 AS a": "already a view",
        "INSERT INTO open.v VALUES (1, 'a', 2)": "rows can't be changed",
        "DELETE FROM open.v": "rows can't be changed",
        "DROP TABLE open.v": "DROP VIEW open.v",
        "DROP VIEW closed.sales": "no view called",
        "SELECT * FROM open.v AT (VERSION => 1)": "older versions",
    }.items():
        assert said in error(shop, query), query
    assert shop.post("/api/schemas/open/tables", json={}).status_code == 422
    assert make_view_a_table(shop).status_code == 422


def make_view_a_table(client):
    from .test_catalog import upload

    seen = upload(client, SALES).json()
    new = {"upload_id": seen["upload_id"], "name": "v", "columns": seen["columns"]}
    return client.post("/api/schemas/open/tables", json=new)


def test_circle(shop):
    rows(shop, "CREATE VIEW open.a AS SELECT 1 AS x")
    rows(shop, "CREATE VIEW open.b AS SELECT * FROM open.a")
    assert "read itself" in error(shop, "CREATE OR REPLACE VIEW open.a AS SELECT * FROM open.b")
    assert rows(shop, "SELECT * FROM open.b") == [["1"]]


def test_reads_with_the_rights_of_its_maker(shop, person):
    rows(shop, "CREATE VIEW open.lyon AS SELECT id, amount FROM closed.sales WHERE city = 'Lyon'")
    bob, eve = person("bob", "viewer"), person("eve", "editor")
    assert rows(bob, "SELECT * FROM open.lyon ORDER BY id") == [["2", "20"], ["3", "30"]]
    assert "does not exist" in error(bob, "SELECT * FROM closed.sales")
    # A view on it is no way around the rights either.
    assert "does not exist" in error(eve, "CREATE VIEW open.mine AS SELECT * FROM closed.sales")
    rows(eve, "CREATE VIEW open.mine AS SELECT sum(amount) AS total FROM open.lyon")
    assert rows(bob, "SELECT * FROM open.mine") == [["50"]]
    # Whoever replaces it can only show what they can read.
    assert "does not exist" in error(eve, "CREATE OR REPLACE VIEW open.lyon AS SELECT * FROM closed.sales")
    assert rows(bob, "SELECT * FROM open.mine") == [["50"]]
    assert "right to write" in error(bob, "CREATE VIEW open.no AS SELECT 1 AS a")


def test_shows_nothing_of_what_it_leaves_out(shop, person):
    """A condition around it could fail on a hidden row, and quote it."""
    rows(shop, "CREATE VIEW open.lyon AS SELECT id, city FROM closed.sales WHERE city = 'Lyon'")
    rows(shop, "CREATE VIEW open.broken AS SELECT CAST(city AS INT) AS n FROM closed.sales")
    bob = person("bob", "viewer")
    said = error(bob, "SELECT * FROM open.lyon WHERE CAST(city AS INT) = 1")
    assert "Lyon" in said and "Metz" not in said
    said = error(bob, "SELECT * FROM open.broken")
    assert "Ask Ada" in said and "Lyon" not in said and "Metz" not in said


def test_when_its_maker_loses_the_right(shop, person):
    eve = person("eve", "editor")
    people = {"everyone": None, "people": [{"user_id": eve.user_id, "level": "read"}]}
    assert shop.put("/api/schemas/closed/access", json=people).status_code == 204
    rows(eve, "CREATE VIEW open.hers AS SELECT * FROM closed.sales")
    bob = person("bob", "viewer")
    assert len(rows(bob, "SELECT * FROM open.hers")) == 3
    assert shop.put("/api/schemas/closed/access", json={"everyone": None, "people": []}).status_code == 204
    assert "Eve, who made it, can't read" in error(bob, "SELECT * FROM open.hers")
    rows(shop, "CREATE OR REPLACE VIEW open.hers AS SELECT * FROM closed.sales")
    assert len(rows(bob, "SELECT * FROM open.hers")) == 3


def test_catalog(shop, person):
    rows(shop, f"CREATE VIEW open.by_city AS {BY_CITY}")
    names = shop.get("/api/schemas/open").json()["tables"]
    assert names == [{"name": "by_city", "description": "", "view": True}]
    assert {"kind": "view", "name": "by_city", "of": "open"} in shop.get("/api/names").json()
    page = "/api/schemas/open/tables/by_city"
    assert shop.patch(page, json={"description": "Per city"}).status_code == 204
    bob = person("bob", "viewer")
    seen = bob.get(page).json()
    assert seen["columns"] == [
        {"name": "city", "type": "text"},
        {"name": "total", "type": "whole number"},
    ]
    assert seen["view"]["sql"] is None and seen["view"]["maker"] == "Ada", "bob can't read closed.sales"
    assert shop.get(page).json()["view"]["sql"] == BY_CITY
    assert seen["description"] == "Per city" and seen["rows"] == []
    assert len(bob.get(f"{page}/rows").json()["rows"]) == 2
    assert bob.get("/api/schemas/closed/tables/sales/rows").status_code == 404
    assert shop.get("/api/schemas/closed/tables/sales/rows").status_code == 404
    assert bob.delete(page).status_code == 403
    assert shop.delete("/api/schemas/open").status_code == 409
    assert shop.delete(page).status_code == 204
    assert shop.get(page).status_code == 404
    assert "still in the trash" in shop.delete("/api/schemas/open").json()["detail"]
    [thrown] = shop.get("/api/trash").json()["tables"]
    assert shop.delete(f"/api/trash/tables/{thrown['id']}").status_code == 204
    assert shop.delete("/api/schemas/open").status_code == 204


def test_on_a_connected_table(shop, crm, person):
    with psycopg.connect("host=localhost port=55432 user=lakedojo dbname=crm_test", autocommit=True) as con:
        con.execute(
            """DROP TABLE IF EXISTS prices; CREATE TABLE prices (id int PRIMARY KEY, label text);
               INSERT INTO prices SELECT n, 'label ' || n FROM generate_series(1, 3000) n;
               GRANT SELECT ON prices TO reader"""
        )
    rows(shop, "CREATE VIEW open.direct AS SELECT * FROM crm.public.prices")
    rows(shop, "CREATE VIEW open.asked AS SELECT * FROM remote_query('crm', 'SELECT id FROM prices')")
    # Two views and the query itself can each have places for connected tables.
    query = """SELECT count(*), sum(a.id) FROM open.direct a JOIN open.asked b USING (id)
               JOIN crm.public.prices c USING (id)"""
    assert rows(shop, query) == [["3000", str(3000 * 3001 // 2)]]
    bob = person("bob", "viewer")
    access = {"everyone": None, "people": []}
    assert shop.put("/api/connections/crm/access", json=access).status_code in (204, 404)
    assert rows(bob, "SELECT max(id) FROM open.direct") == [["3000"]]
    assert sql(bob, "SELECT * FROM crm.public.prices")["status"] == "failed"


def test_shifu(shop, claude):
    set_up(shop)
    rows(shop, f"CREATE VIEW open.by_city AS {BY_CITY}")
    claude.script = [
        [call("describe_tables", tables=["open.by_city"])],
        [call("run_sql", title="Look", sql="SELECT * FROM open.by_city")],
        [say("Done.")],
    ]
    _, events = answer(shop, "Cities?")
    assert "- open.by_city (view)" in claude.requests[0]["messages"][0]["content"]
    assert "total (whole number)" in tool_results(claude)[0]["content"] or len(events) > 1
    assert next(e for e in events if e["type"] == "result")["row_count"] == 2


def test_shifu_proposes_one(shop, claude):
    set_up(shop)
    change, place, _, _ = propose(shop, claude, f"CREATE VIEW open.v (a, b) AS {BY_CITY}")
    assert (change["kind"], change["can_undo"], len(change["rows"])) == ("create_view", True, 2)
    assert [column["name"] for column in change["columns"]] == ["a", "b"]
    assert "no table called v" in error(shop, "SELECT * FROM open.v")
    assert accept(shop, change, place).json()["state"] == "done"
    assert len(rows(shop, "SELECT a, b FROM open.v")) == 2
    assert shop.post(f"{place}/undo").json()["state"] == "undone"
    assert "no table called v" in error(shop, "SELECT * FROM open.v")
    rows(shop, "CREATE VIEW open.v AS SELECT 1 AS a")
    change, place, _, _ = propose(shop, claude, "DROP VIEW open.v")
    assert (change["kind"], change["can_undo"]) == ("drop_view", True)
    # It was replaced since the person looked.
    rows(shop, "CREATE OR REPLACE VIEW open.v AS SELECT 2 AS a")
    assert accept(shop, change, place).status_code == 412


def test_places_have_their_own_names():
    found = understand("SELECT * FROM a.v JOIN crm.s.t USING (id)", {("a", "v"): "view_0"}, "x_")
    assert (
        found.sql == 'SELECT * FROM temp.main."view_0" AS "v" JOIN temp.main."x_outside_0" AS "t" USING (id)'
    )


def test_the_sql_is_for_people_who_may_read_what_is_behind(admin, person):
    make_schema(admin, "inside")
    make_table(admin, "inside").raise_for_status()
    make_schema(admin, "open", everyone="read")
    text = "SELECT count(*) AS n FROM inside.people WHERE 'a secret word' <> ''"
    assert sql(admin, f"CREATE VIEW open.counted AS {text}")["status"] == "done"
    vic = person("vic", "viewer")
    shown = vic.get("/api/schemas/open/tables/counted").json()
    assert shown["view"]["sql"] is None and "secret" not in json.dumps(shown)
    read = sql(vic, "SELECT * FROM open.counted")
    assert read["status"] == "done", read
    assert admin.get("/api/schemas/open/tables/counted").json()["view"]["sql"] == text
    admin.put("/api/schemas/inside/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert vic.get("/api/schemas/open/tables/counted").json()["view"]["sql"] == text
