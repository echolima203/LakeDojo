"""Shifu on the tables of connected databases."""

import time

import psycopg
import pytest

from lakedojo.connections import TableLists
from lakedojo.main import app

from . import test_connections, test_databricks
from .fake_claude import call, say
from .test_catalog import make_schema
from .test_shifu import answer, set_up, tool_results

crm, other_database = test_connections.crm, test_connections.other_database
dbx, workspace = test_databricks.dbx, test_databricks.workspace


def run_sql(sql: str) -> list:
    return [call("run_sql", title="Look", sql=sql)]


def results(events: list[dict]) -> list[dict]:
    return [e for e in events if e["type"] == "result"]


def known(client, connection: str) -> None:
    app.state.table_lists = TableLists()
    assert client.get(f"/api/connections/{connection}/tables").status_code == 200


@pytest.fixture
def shop(admin, crm, claude):
    assert set_up(admin).status_code == 204
    with psycopg.connect("host=localhost port=55432 user=lakedojo dbname=crm_test", autocommit=True) as con:
        con.execute(
            """DROP TABLE IF EXISTS prices; CREATE TABLE prices (id int PRIMARY KEY, "Label" text);
               INSERT INTO prices SELECT n, 'secret ' || n FROM generate_series(1, 30) n;
               GRANT SELECT ON prices TO reader"""
        )
        known(admin, "crm")
        yield admin


def test_finds_describes_and_reads(shop, claude):
    claude.script = [
        [call("find_tables", words="public pric")],
        [call("describe_tables", tables=["crm.public.prices", "crm.public.nope", "nope.a.b"])],
        run_sql("SELECT * FROM crm.public.prices ORDER BY id"),
        run_sql("SELECT * FROM remote_query('crm', 'SELECT count(*) AS n FROM prices')"),
        [say("Done.")],
    ]
    _, events = answer(shop, "Prices?")
    first = claude.requests[0]["messages"][0]["content"]
    assert "- crm (PostgreSQL): in " in first and "in public: orders, prices" in first
    said = [r["content"][-1]["content"] for r in (q["messages"][-1] for q in claude.requests[1:])]
    assert said[0] == "crm.public.prices"
    assert "crm.public.prices\n  id (int4, key)\n  Label (text)" in said[1]
    assert [r["row_count"] for r in results(events)] == [30, 1]
    assert "secret" not in str(claude.requests), "values are hidden"


def test_only_with_the_rights_of_the_person(shop, claude, person):
    bob = person("bob", "editor")
    claude.script = [
        [call("find_tables", words="")],
        [call("describe_tables", tables=["crm.public.prices"])],
        run_sql("SELECT * FROM crm.public.prices"),
        run_sql("SELECT * FROM remote_query('crm', 'SELECT 1')"),
        [say("No.")],
    ]
    _, events = answer(bob, "Prices?")
    assert "crm" not in claude.requests[0]["messages"][0]["content"]
    assert results(events) == [] and "prices" not in str(claude.requests[1]["messages"][-1])


def test_only_the_chosen_tables(shop, claude):
    make_schema(shop, "own")
    claude.script = [
        run_sql("SELECT id FROM crm.PUBLIC.Prices"),
        run_sql("SELECT * FROM crm.public.orders"),
        run_sql("SELECT * FROM remote_query('crm', 'SELECT 1')"),
        [call("find_tables", words="")],
        [say("Done.")],
    ]
    _, events = answer(shop, "Prices?", tables=[["crm", "public", "prices"]])
    assert [r["row_count"] for r in results(events)] == [30]
    assert "- crm (PostgreSQL): public.prices" in claude.requests[0]["messages"][0]["content"]
    assert tool_results(claude)[0]["content"] == "crm.public.prices"
    claude.script = [run_sql("SELECT * FROM crm.public.prices"), [say("No.")]]
    _, events = answer(shop, "Prices?", tables=[["own", "nothing"]])
    assert results(events) == [] and tool_results(claude)[0]["is_error"]


def test_an_admin_can_turn_it_off(shop, claude):
    assert set_up(shop, connected=False).status_code == 204
    assert shop.get("/api/shifu/settings").json()["connected"] is False
    claude.script = [
        run_sql("SELECT * FROM crm.public.prices"),
        [call("describe_tables", tables=["crm.public.prices"])],
        [say("No.")],
    ]
    _, events = answer(shop, "Prices?")
    assert results(events) == [] and "Label" not in str(claude.requests)
    assert "crm" not in claude.requests[0]["messages"][0]["content"]


def test_few_queries_that_cost_money(admin, dbx, claude):
    assert set_up(admin, paid_queries=5).status_code == 204
    known(admin, "dbx")
    queries = [run_sql(f"SELECT id FROM dbx.sales.orders WHERE id = {n}") for n in range(7)]
    claude.script = [[call("describe_tables", tables=["dbx.sales.orders"])], *queries, [say("Enough.")]]
    _, events = answer(admin, "Orders?")
    assert len(results(events)) == 5 and len(dbx.statements) == 5
    assert "costs the person money" in claude.requests[0]["messages"][0]["content"]
    assert "an admin allows no more" in tool_results(claude)[0]["content"]


def test_no_limit_by_default(admin, dbx, claude):
    assert set_up(admin).status_code == 204
    assert admin.get("/api/shifu/settings").json()["paid_queries"] is None
    known(admin, "dbx")
    queries = [run_sql(f"SELECT id FROM dbx.sales.orders WHERE id = {n}") for n in range(7)]
    claude.script = [[call("describe_tables", tables=["dbx.sales.orders"])], *queries, [say("Done.")]]
    _, events = answer(admin, "Orders?")
    assert len(results(events)) == 7


def test_a_table_from_a_connected_one(shop, claude):
    make_schema(shop, "own")
    create = 'CREATE TABLE own.prices AS SELECT id, "Label" AS label FROM crm.public.prices WHERE id > 5'
    claude.script = [[call("propose_table_change", title="Keep them", sql=create)], [say("Look.")]]
    chat, events = answer(shop, "Keep the prices here")
    [change] = [e for e in events if e["type"] == "change"]
    assert (change["kind"], change["affected"], len(change["rows"])) == ("create", 25, 20)
    question = shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["id"]
    path = f"/api/shifu/questions/{question}/changes/{change['id']}/accept"
    done = shop.post(path, json={"version": change["version"]})
    assert done.status_code == 200, done.text
    assert shop.get("/api/schemas/own/tables/prices").json()["row_count"] == 25
    insert = "INSERT INTO own.prices SELECT * FROM remote_query('crm', 'SELECT 1, 2')"
    copy = "COPY INTO own.prices FROM remote_query('crm', 'SELECT * FROM prices') NEW ROWS BY id KEY id"
    claude.script = [[call("propose_table_change", title="No", sql=sql)] for sql in (insert, copy)] + [
        [say("No")]
    ]
    _, events = answer(shop, "More")
    assert not [e for e in events if e["type"] == "change"]


def test_many_tables_are_not_all_sent(shop, claude):
    remote = [{"schema": f"s{n % 3}", "name": f"t{n}", "sql": "", "view": False} for n in range(400)]
    lists = app.state.table_lists
    [key] = lists._found
    lists._found[key] = (time.monotonic(), remote)
    claude.script = [[call("find_tables", words="s1 t39")], [say("Done.")]]
    answer(shop, "What is there?")
    first = claude.requests[0]["messages"][0]["content"]
    assert "400 tables, so use find_tables. Schemas: s0 (134), s1 (133), s2 (133)" in first
    assert tool_results(claude)[0]["content"].split() == ["crm.s1.t391", "crm.s1.t394", "crm.s1.t397"]


def test_knows_the_page(shop, claude):
    claude.script = [[say("Prices.")]]
    answer(shop, "Explain", page="/connected/crm/tables/public/prices")
    assert "the table prices in the schema public of the connected database crm" in str(claude.requests[0])
