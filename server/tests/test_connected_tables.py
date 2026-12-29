"""Tables of other databases as connection.schema.table, without a copy."""

import time

import psycopg
import pytest

from lakedojo import connections
from lakedojo.connections import TableLists
from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.outside import query_for
from lakedojo.remote_databricks import DIALECT as DATABRICKS
from lakedojo.remote_mysql import DIALECT as MYSQL
from lakedojo.remote_oracle import DIALECT as ORACLE
from lakedojo.remote_postgresql import DIALECT as POSTGRESQL
from lakedojo.remote_sql_server import DIALECT as SQL_SERVER
from lakedojo.statement import understand

from . import test_connections, test_databricks, test_mysql, test_sql_server
from .test_catalog import make_schema
from .test_connections import sql

crm, other_database = test_connections.crm, test_connections.other_database
dbx, workspace = test_databricks.dbx, test_databricks.workspace

COLUMNS = [
    {"name": "id", "type": "int"},
    {"name": "Name", "type": "varchar"},
    {"name": "day", "type": "date"},
    {"name": "came", "type": "timestamp"},
    {"name": "price", "type": "numeric"},
]


def asked(query: str, dialect=POSTGRESQL, utc: bool = True, columns=COLUMNS) -> list[str]:
    tables = understand(query).outside
    return [query_for(table, "T", columns, dialect, 1001, utc)[0] for table in tables]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("SELECT * FROM crm.s.t", "SELECT * FROM T LIMIT 1001"),
        ("SELECT id, name FROM crm.s.t LIMIT 5 OFFSET 2", 'SELECT "id", "Name" FROM T LIMIT 7'),
        ("SELECT id * 2 FROM crm.s.t", 'SELECT "id" FROM T LIMIT 1001'),
        ("SELECT * FROM crm.s.t WHERE id = 3 AND price > 1.5",
         'SELECT * FROM T WHERE "id" = 3 AND "price" > 1.5 LIMIT 1001'),
        ("SELECT id FROM crm.s.t WHERE 5 < id AND id IN (6, 7)",
         'SELECT "id" FROM T WHERE "id" > 5 AND "id" IN (6, 7) LIMIT 1001'),
        ("SELECT id FROM crm.s.t WHERE day BETWEEN '2026-01-01' AND DATE '2026-02-01'",
         """SELECT "id", "day" FROM T WHERE "day" >= DATE '2026-01-01' AND "day" <= DATE '2026-02-01'"""
         " LIMIT 1001"),
        ("SELECT id FROM crm.s.t WHERE name = 'x' AND came IS NOT NULL",
         """SELECT "id", "Name", "came" FROM T WHERE "Name" = 'x' AND "came" IS NOT NULL LIMIT 1001"""),
        # What another database could see differently stays here, and then the limit does too.
        ("SELECT id FROM crm.s.t WHERE name > 'x' AND id > 2 LIMIT 3",
         'SELECT "id", "Name" FROM T WHERE "id" > 2'),
        ("SELECT id FROM crm.s.t WHERE name = 'it''s' OR id = 2", 'SELECT "id", "Name" FROM T'),
        ("SELECT id FROM crm.s.t WHERE id = '3'", 'SELECT "id" FROM T'),
        ("SELECT id FROM crm.s.t WHERE name = 3", 'SELECT "id", "Name" FROM T'),
        ("SELECT id FROM crm.s.t WHERE day = '1 May'", 'SELECT "id", "day" FROM T'),
        # No limit where more rows are needed for the answer.
        ("SELECT id FROM crm.s.t ORDER BY id LIMIT 3", 'SELECT "id" FROM T'),
        ("SELECT DISTINCT id FROM crm.s.t LIMIT 3", 'SELECT "id" FROM T'),
        ("SELECT sum(id) FROM crm.s.t LIMIT 3", 'SELECT "id" FROM T'),
        ("SELECT id FROM crm.s.t GROUP BY ALL LIMIT 3", 'SELECT "id" FROM T'),
        ("SELECT row_number() OVER () FROM crm.s.t WHERE id > 1 LIMIT 3",
         'SELECT "id" FROM T WHERE "id" > 1'),
        ("SELECT id FROM crm.s.t TABLESAMPLE 10% WHERE id > 2 LIMIT 3", 'SELECT "id" FROM T'),
        ("SELECT id FROM crm.s.t USING SAMPLE 3", 'SELECT "id" FROM T'),
        ("SELECT id FROM crm.s.t LIMIT 10%", 'SELECT "id" FROM T'),
        ("SELECT id FROM (SELECT id FROM crm.s.t) ORDER BY id", 'SELECT "id" FROM T'),
        ("SELECT id FROM crm.s.t UNION ALL SELECT 1", 'SELECT "id" FROM T'),
        ("INSERT INTO sales.x SELECT * FROM crm.s.t", "SELECT * FROM T"),
        ("CREATE TABLE sales.x AS SELECT * FROM crm.s.t WHERE id < 9", 'SELECT * FROM T WHERE "id" < 9'),
        ("DELETE FROM sales.x WHERE id IN (SELECT id FROM crm.s.t WHERE id > 4)",
         'SELECT "id" FROM T WHERE "id" > 4'),
        # Columns.
        ("SELECT count(*) FROM crm.s.t", "SELECT COUNT(*) AS n FROM T"),
        ("SELECT t FROM crm.s.t", "SELECT * FROM T LIMIT 1001"),
        ("SELECT #1 FROM crm.s.t", "SELECT * FROM T LIMIT 1001"),
        ("SELECT max(COLUMNS('a')) FROM crm.s.t", "SELECT * FROM T"),
        ("SELECT a FROM crm.s.t AS o(a, day) WHERE day = 3", "SELECT * FROM T"),
        ("WITH w AS (SELECT * FROM crm.s.t WHERE id = 1) SELECT id FROM w", 'SELECT * FROM T WHERE "id" = 1'),
        ("SUMMARIZE crm.s.t", "SELECT * FROM T"),
        ("DESCRIBE crm.s.t", "SELECT * FROM T LIMIT 1"),
    ],
)  # fmt: skip
def test_what_goes_along(query, expected):
    assert asked(query) == [expected]


def test_joins():
    join = "SELECT a.id FROM crm.s.t a {} JOIN crm.s.u b ON a.id = b.price WHERE {} LIMIT 2"
    both = [
        'SELECT "id", "price" FROM T WHERE "id" > 1',
        'SELECT "id", "price" FROM T WHERE "price" > 2',
    ]
    for kind in ("", "LEFT", "FULL"):
        assert asked(join.format(kind, "a.id > 1 AND b.price > 2")) == both
    # Without a name in front, a column can belong to either one.
    assert asked(join.format("", "id > 1")) == ['SELECT "id", "price" FROM T'] * 2
    # The nearest row must stay the nearest.
    nearest = "SELECT a.id FROM crm.s.t a ASOF JOIN crm.s.u b ON a.id >= b.price WHERE b.price > 2"
    assert asked(nearest) == ['SELECT "id", "price" FROM T'] * 2
    assert asked("SELECT id FROM crm.s.t NATURAL JOIN crm.s.u") == ["SELECT * FROM T"] * 2


def test_dialects():
    query = "SELECT id FROM crm.s.t WHERE name = 'x' AND came >= '2026-01-02 03:04' AND id > 0 LIMIT 3"
    assert asked(query, SQL_SERVER) == [
        "SELECT [id], [Name], [came] FROM T WHERE [Name] = N'x' AND [id] > 0"
    ], "a timestamp in SQL Server is not a time"
    moments = [{"name": "came", "type": "datetime2"}]
    assert asked(
        "SELECT came FROM crm.s.t WHERE came < '2026-01-02' LIMIT 3", SQL_SERVER, columns=moments
    ) == ["SELECT [came] FROM T WHERE [came] < CAST('2026-01-02 00:00:01.000000' AS datetime2(6))"]
    assert asked("SELECT id FROM crm.s.t LIMIT 3", SQL_SERVER) == ["SELECT TOP 3 [id] FROM T"]
    assert asked(query, MYSQL) == [
        "SELECT `id`, `Name`, `came` FROM T WHERE `Name` = 'x'"
        " AND `came` >= TIMESTAMP '2026-01-02 03:04:00.000000' AND `id` > 0"
    ]
    moments = [{"name": "CAME", "type": "datetime"}]
    assert asked("SELECT came FROM crm.s.t WHERE came <= '2026-01-02'", ORACLE, columns=moments) == [
        """SELECT "CAME" FROM T WHERE "CAME" <= CAST(TIMESTAMP '2026-01-02 00:00:01.000000' AS DATE)"""
    ]
    assert asked("SELECT id FROM crm.s.t LIMIT 3", ORACLE) == ['SELECT "id" FROM T FETCH FIRST 3 ROWS ONLY']
    assert asked("SELECT came FROM crm.s.t WHERE came > '2026-01-02'", DATABRICKS, utc=False) == [
        "SELECT `came` FROM T WHERE `came` > TIMESTAMP '2026-01-01 00:00:00.000000+00:00'"
    ]


def test_the_same_name_with_other_capitals():
    columns = [{"name": "id", "type": "int"}, {"name": "ID", "type": "int"}]
    assert asked("SELECT id FROM crm.s.t WHERE id = 1", columns=columns) == ['SELECT "id", "ID" FROM T']


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM system.information_schema.tables",
        "SELECT * FROM (SELECT 1 FROM Temp.main.x)",
        "SELECT * FROM crm.s.t AT (VERSION => 1)",
        "SELECT * FROM a.b.c.d",
        "SELECT * FROM crm.pg_read_file('x')",
        "DROP TABLE crm.s.t",
        "INSERT INTO crm.s.t SELECT 1",
        "DELETE FROM crm.s.t",
        "UPDATE crm.s.t SET id = 1",
        "CREATE TABLE crm.s.t AS SELECT 1",
    ],
)
def test_refused(query):
    with pytest.raises(LakeError):
        understand(query)


def test_the_place_in_the_sql():
    """Letters with accents take more than one byte, and names can hold anything."""
    query = 'SELECT \'é\' AS "é", o.id FROM crm /* c */ . "S.é""x" . "t é" o, crm.s."FROM crm.s.t"'
    statement = understand(query)
    assert [(t.schema, t.name) for t in statement.outside] == [('S.é"x', "t é"), ("s", "FROM crm.s.t")]
    assert statement.sql == (
        'SELECT \'é\' AS "é", o.id FROM temp.main."outside_0" o, temp.main."outside_1" AS "FROM crm.s.t"'
    )


# With real databases

QUERIES = """
SELECT * FROM {t} ORDER BY id
SELECT count(*) FROM {t}
SELECT count(*), sum(amount), min(day), max(came) FROM {t} WHERE id > 1
SELECT id FROM {t} WHERE name = 'abc' ORDER BY id
SELECT id FROM {t} WHERE name IN ('abc', 'Ébc', '') ORDER BY id
SELECT id FROM {t} WHERE name <> 'abc' ORDER BY id
SELECT id FROM {t} WHERE name > 'B' ORDER BY id
SELECT id FROM {t} WHERE name IS NOT NULL AND name LIKE 'a%' ORDER BY id
SELECT id FROM {t} WHERE name IS NULL ORDER BY id
SELECT id FROM {t} WHERE day = '2026-01-02' ORDER BY id
SELECT id FROM {t} WHERE day > '2026-01-01' AND day <= DATE '2026-01-03' ORDER BY id
SELECT id FROM {t} WHERE came >= '2026-01-02 10:00:00.5' ORDER BY id
SELECT id FROM {t} WHERE came = '2026-01-02 10:00:00.5' ORDER BY id
SELECT id FROM {t} WHERE came < TIMESTAMP '2026-01-02 10:00:00.5' ORDER BY id
SELECT id FROM {t} WHERE came IS NOT NULL ORDER BY id
SELECT id FROM {t} WHERE amount = 0.1 ORDER BY id
SELECT id FROM {t} WHERE amount <= 0.1 ORDER BY id
SELECT id FROM {t} WHERE amount <> 0.1 ORDER BY id
SELECT id FROM {t} WHERE amount BETWEEN -5 AND 1.5 ORDER BY id
SELECT id FROM {t} WHERE ratio = 0.1 ORDER BY id
SELECT id FROM {t} WHERE ratio <= 0.1 OR id = 4 ORDER BY id
SELECT id FROM {t} WHERE 2 <= id ORDER BY id DESC
SELECT count(*) FROM (SELECT * FROM {t} LIMIT 2)
SELECT count(*) FROM (SELECT id FROM {t} WHERE id > 1 LIMIT 2 OFFSET 1)
SELECT a.id, b.name FROM {t} a LEFT JOIN {t} b ON a.id = b.id + 1 WHERE a.id > 1 ORDER BY 1
SELECT a.id, b.name FROM {t} a LEFT JOIN {t} b ON a.id = b.id + 1 WHERE b.id < 3 ORDER BY 1
SELECT a.id FROM {t} a WHERE EXISTS (SELECT 1 FROM {t} b WHERE b.id = a.id + 1 AND b.id > 2) ORDER BY 1
WITH w AS (SELECT * FROM {t}) SELECT day, count(*) FROM w GROUP BY ALL ORDER BY ALL
SELECT id, row_number() OVER (ORDER BY id DESC) AS n FROM {t} QUALIFY n < 3 ORDER BY id
""".strip().splitlines()

ROWS = """(1, 'abc', '2026-01-01', '2026-01-01 10:00:00', 0.1, 0.1),
    (2, 'ABC', '2026-01-02', '2026-01-02 10:00:00.5', -5, 1e10),
    (3, 'abc ', '2026-01-03', '2026-01-03 10:00:00', 1.5, -0.5),
    (4, NULL, NULL, NULL, NULL, NULL),
    (5, '', '2026-01-04', '2026-01-02 10:00:00', 0.2, 0.30000000000000004)"""


def same_answers(client, table: str, name: str, inner: str) -> None:
    """Each query must say the same as when all rows come here first."""
    whole = f"(FROM remote_query('{name}', '{inner}'))"
    for query in QUERIES:
        ours, right = (sql(client, query.format(t=place)) for place in (table, whole))
        assert ours["status"] == "done", (query, ours["error"])
        assert (ours["rows"], ours["columns"]) == (right["rows"], right["columns"]), query


def fresh() -> None:
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")


@pytest.fixture
def owner(crm):
    with psycopg.connect("host=localhost port=55432 user=lakedojo dbname=crm_test", autocommit=True) as con:
        yield con


@pytest.mark.parametrize("moment", ["timestamp", "timestamptz"])
@pytest.mark.parametrize("text", ["text", "char(5)"])
def test_postgresql(admin, owner, moment, text):
    owner.execute(
        f"""DROP TABLE IF EXISTS "Things" CASCADE;
            CREATE TABLE "Things" (id int, name {text}, day date, came {moment}, amount numeric(10, 3),
                ratio float8);
            INSERT INTO "Things" VALUES {ROWS};
            GRANT SELECT ON "Things" TO reader;"""
    )
    same_answers(admin, "crm.public.things", "crm", 'SELECT * FROM "Things"')
    # Another one with the same letters, so now the capitals matter.
    owner.execute("CREATE TABLE IF NOT EXISTS things (id int); GRANT SELECT ON things TO reader")
    assert sql(admin, "SELECT * FROM crm.public.THINGS")["error"] == (
        'Several tables are called crm.public.THINGS. Write the capitals too, between ".'
    )
    assert sql(admin, "SELECT count(*) FROM crm.public.things")["rows"] == [["0"]]
    assert sql(admin, 'SELECT count(*) FROM crm.public."Things"')["rows"] == [["5"]]
    owner.execute('DROP TABLE things; DROP TABLE "Things"')


@pytest.mark.parametrize("server", test_mysql.PORTS)
def test_mysql_and_mariadb(admin, server):
    try:
        con = test_mysql.as_owner(test_mysql.PORTS[server])
    except test_mysql.pymysql.Error:
        pytest.skip("tests/mysql.yml is not running")
    with con, con.cursor() as cursor:
        cursor.execute("CREATE DATABASE IF NOT EXISTS follow")
        cursor.execute("DROP TABLE IF EXISTS follow.things")
        cursor.execute(
            """CREATE TABLE follow.things (id int, name varchar(20), day date, came timestamp(6) NULL,
                   amount decimal(10, 3), ratio double)"""
        )
        cursor.execute(f"INSERT INTO follow.things VALUES {ROWS}")
        cursor.execute("CREATE OR REPLACE VIEW follow.seen AS SELECT id FROM follow.things")
    fresh()
    settings = test_mysql.SHOP | {"port": test_mysql.PORTS[server], "database": "follow"}
    settings |= {"username": "root", "password": "Test-only-1"}
    assert admin.post("/api/connections", json=settings).status_code == 201
    same_answers(admin, "shop.follow.things", "shop", "SELECT * FROM follow.things")
    views = {t["name"]: t["view"] for t in admin.get("/api/connections/shop/tables").json()}
    assert (views["things"], views["seen"]) == (False, True)


@pytest.mark.skipif(not test_sql_server.running(), reason="tests/sql_server.yml is not running")
@pytest.mark.parametrize("moment", ["datetime", "datetime2(7)", "datetimeoffset"])
def test_sql_server_kinds(admin, moment):
    with test_sql_server.as_owner() as con, con.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS things")
        cursor.execute(
            f"""CREATE TABLE things (id int, name nvarchar(20), day date, came {moment},
                    amount decimal(10, 3), ratio float)"""
        )
        cursor.execute(f"INSERT INTO things VALUES {ROWS}")
        cursor.execute("CREATE OR ALTER VIEW seen AS SELECT id FROM things")
    fresh()
    settings = test_sql_server.CRM | {"name": "erp", "database": "master"}
    settings |= {"username": "sa", "password": "Test-only-1"}
    assert admin.post("/api/connections", json=settings).status_code == 201
    same_answers(admin, "erp.dbo.Things", "erp", "SELECT * FROM things")
    views = {t["name"]: t["view"] for t in admin.get("/api/connections/erp/tables").json()}
    assert (views["things"], views["seen"]) == (False, True)


@pytest.mark.parametrize("moment", ["timestamp", "timestamptz"])
def test_databricks(admin, dbx, moment):
    dbx.db.execute(
        f"""CREATE TABLE sales.things (id int, name text, day date, came {moment}, amount decimal(10, 3),
            ratio double); INSERT INTO sales.things VALUES {ROWS}"""
    )
    same_answers(admin, "dbx.sales.things", "dbx", "SELECT * FROM sales.things")
    before = len(dbx.statements)
    found = sql(admin, "SELECT count(*) FROM dbx.sales.things a JOIN dbx.sales.things b USING (id)")
    assert found["rows"] == [["5"]]
    assert len(dbx.statements) == before + 1, "the same question is asked once"


def test_with_own_tables_and_changes(admin, owner):
    make_schema(admin)
    owner.execute(
        """DROP TABLE IF EXISTS prices; CREATE TABLE prices (id int, price int);
           INSERT INTO prices SELECT n, n * 10 FROM generate_series(1, 3000) n;
           GRANT SELECT ON prices TO reader"""
    )
    for change, count in [
        ("CREATE TABLE sales.own AS SELECT * FROM crm.public.prices", 3000),
        ("INSERT INTO sales.own SELECT id + 5000, price FROM crm.public.prices WHERE id <= 2", 2),
        ("UPDATE sales.own SET price = p.price + 1 FROM crm.public.prices p WHERE own.id = p.id AND p.id < 4",
         3),
        ("DELETE FROM sales.own WHERE id IN (SELECT id FROM crm.public.prices WHERE id > 3)", 2997),
        ("CREATE OR REPLACE TABLE sales.own AS SELECT o.* FROM sales.own o JOIN crm.public.prices USING (id)",
         3),
    ]:  # fmt: skip
        found = sql(admin, change)
        assert (found["status"], found["row_count"]) == ("done", count), (change, found["error"])
    rows = sql(
        admin, "SELECT o.id, o.price - p.price FROM sales.own o, crm.public.prices p WHERE o.id = p.id"
    )
    assert sorted(rows["rows"]) == [["1", "1"], ["2", "1"], ["3", "1"]]
    many = sql(admin, "SELECT * FROM crm.public.prices")
    assert (len(many["rows"]), many["more"], many["row_count"]) == (1000, True, None)
    assert [row[0] for row in sql(admin, "DESCRIBE crm.public.prices")["rows"]] == ["id", "price"]


def test_who_may_read_them(admin, owner, person):
    owner.execute(
        "DROP TABLE IF EXISTS prices; CREATE TABLE prices (id int); GRANT SELECT ON prices TO reader"
    )
    bob = person("bob", "editor")
    refused = "There is no connection called crm, or you don't have access to it."
    found = sql(bob, "FROM crm.public.prices")
    assert (found["rows"], found["error"]) == ([], refused)
    owner.execute("REVOKE ALL ON prices FROM reader")
    for name in ("prices", "nope"):
        found = sql(admin, f"FROM crm.public.{name}")
        assert found["status"] == "failed"
        assert "prices" in found["error"] or "does not exist, or its account" in found["error"]


def test_search_finds_them_for_those_who_may(admin, owner, person):
    owner.execute("CREATE TABLE IF NOT EXISTS prices (id int); GRANT SELECT ON prices TO reader")
    bob = person("bob", "viewer")
    app.state.table_lists = TableLists()

    def names(client) -> list[dict]:
        return [one for one in client.get("/api/names").json() if one["kind"] == "connected"]

    until = time.monotonic() + 10
    while not names(admin) and time.monotonic() < until:
        time.sleep(0.05)
    assert {"kind": "connected", "name": "prices", "schema": "public", "of": "crm"} in names(admin)
    assert names(bob) == []
    assert bob.get("/api/connections/crm/tables?known=true").status_code == 404
    people = {"everyone": None, "people": [{"user_id": bob.user_id, "level": "read"}]}
    assert admin.put("/api/connections/crm/access", json=people).status_code == 204
    assert names(bob) == names(admin)
    # What is remembered can be old, and a look at the page is always new.
    owner.execute("CREATE TABLE later (id int); GRANT SELECT ON later TO reader")
    try:
        old, new = (
            [t["name"] for t in bob.get(f"/api/connections/crm/tables{how}").json()]
            for how in ("?known=true", "")
        )
        assert ("later" in old, "later" in new) == (False, True)
        assert "later" in [one["name"] for one in names(bob)]
    finally:
        owner.execute("DROP TABLE later")


def test_very_long_lists(admin, owner, person, monkeypatch):
    names = [f"big{schema}.t{n}" for schema, count in (("a", 40), ("b", 3)) for n in range(count)]
    owner.execute("CREATE SCHEMA biga; CREATE SCHEMA bigb; GRANT USAGE ON SCHEMA biga, bigb TO reader")
    try:
        owner.execute(";".join(f"CREATE TABLE {name} (id int)" for name in names))
        owner.execute("GRANT SELECT ON ALL TABLES IN SCHEMA biga, bigb TO reader")
        monkeypatch.setattr(connections, "SHOWN_TABLES", 12)
        shown = admin.get("/api/connections/crm/tables").json()
        counts = [sum(t["schema"] == schema for t in shown) for schema in ("biga", "bigb")]
        # Every schema is there, and the small one is complete.
        assert len(shown) == 12 and counts[0] > 1 and counts[1] == 3

        def find(words, client=admin):
            tables = client.get("/api/connections/crm/tables", params={"known": True, "words": words})
            all_names = client.get("/api/names/connected", params={"words": words})
            assert all_names.status_code == 200
            by_name = sorted((t["schema"], t["name"]) for t in all_names.json())
            assert tables.status_code == 404 or by_name == sorted(
                (t["schema"], t["name"]) for t in tables.json()
            )
            return by_name

        assert find("T39") == [("biga", "t39")]
        assert find("bigb t") == [("bigb", f"t{n}") for n in range(3)]
        assert find("nothing_like_this") == []
        assert find("t39", person("bob", "viewer")) == []
        # A table that is not in the short list still opens and answers.
        place = "schema=biga&table=t39"
        assert admin.get(f"/api/connections/crm/preview?{place}").json()["rows"] == []
        assert sql(admin, "SELECT count(*) FROM crm.biga.T39")["rows"] == [["0"]]
    finally:
        owner.execute("DROP SCHEMA biga, bigb CASCADE")


def test_a_name_that_is_taken(admin, crm):
    reply = admin.post("/api/connections", json=test_connections.CRM | {"name": "lake"})
    assert (reply.status_code, reply.json()["detail"]) == (
        422,
        "LakeDojo uses this name itself. Choose another one.",
    )
