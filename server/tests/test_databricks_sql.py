"""Statements and functions as people write them in Databricks."""

import pytest

from lakedojo.databricks_sql import split, translate
from lakedojo.lake import LakeError
from lakedojo.main import app
from lakedojo.statement import understand

from .test_catalog import make_schema, make_table
from .test_connections import sql

ORDERS = b"id,city,amount,day\n1,Metz,10,2026-01-05\n2,Lyon,20,2026-02-10\n3,Lyon,30,2026-02-28\n"


@pytest.fixture
def shop(admin):
    make_schema(admin, "sales")
    make_table(admin, "sales", "orders", ORDERS)
    return admin


def rows(client, query):
    result = sql(client, query)
    assert result["status"] == "done", (query, result["error"])
    return result["rows"]


def error(client, query):
    result = sql(client, query)
    assert result["status"] == "failed", query
    return result["error"]


# Functions


@pytest.mark.parametrize(
    ("expression", "value"),
    [
        ("date_format(day, 'yyyy/MM')", "2026/02"),
        ("nvl(NULL, amount)", "20"),
        ("to_date('10/02/2026', 'dd/MM/yyyy')", "2026-02-10"),
        ("to_date('2026-02-10')", "2026-02-10"),
        ("to_timestamp('2026-02-10 10:00:00')", "2026-02-10 10:00:00"),
        ("date_add(day, 3)", "2026-02-13"),
        ("date_sub(day, amount)", "2026-01-21"),
        ("datediff(day, '2026-02-01')", "9"),
        ("datediff(month, '2026-01-01', day)", "1"),
        ("add_months(day, 1)::DATE", "2026-03-10"),
        ("trunc(day, 'MM')", "2026-02-01"),
        ("date_trunc('MM', day)::DATE", "2026-02-01"),
        ("from_unixtime(0)", "1970-01-01 00:00:00"),
        ("unix_timestamp('2026-02-10', 'yyyy-MM-dd')", "1770681600"),
        ("substring_index('a.b.c', '.', 2)", "a.b"),
        ("format_number(1234.5, 2)", "1,234.50"),
        ("get_json_object('{\"a\": 5}', '$.a')", "5"),
        ("element_at(array(7, 8), 2)", "8"),
        ("aggregate(array(1, 2), 0, (a, x) -> a + x)", "3"),
        ("city rlike 'Ly.n'", "true"),
        ("isnull(city)", "false"),
        ("size(array(1, 2))", "2"),
    ],
)
def test_functions(shop, expression, value):
    assert rows(shop, f"SELECT {expression} AS v FROM sales.orders WHERE id = 2") == [[value]]


def test_what_ran_is_shown(shop):
    result = sql(shop, "SELECT collect_list(id) AS ids FROM sales.orders WHERE city = 'Lyon' -- both")
    assert result["rows"] == [["[2, 3]"]] and "ARRAY_AGG" in result["ran_as"].upper()
    assert "ran_as" not in sql(shop, "SELECT list(id) FROM sales.orders")


def test_what_duckdb_has_keeps_its_meaning():
    """Or the same words would mean two things, depending on what stands next to them."""
    for own in (
        "dayofweek(d)", "split(s, '.')", "arr[1]", "date_trunc('month', d)", "date_add(d, INTERVAL 1 DAY)",
        "datediff('day', a, b)", "trunc(5.7)",
    ):  # fmt: skip
        assert not understand(f"SELECT {own} FROM s.t").ran_as, own
        inside = understand(f"SELECT nvl({own}, 1) FROM s.t").sql
        assert own.split("(")[0] in inside.replace("date_diff(", "datediff("), own
    assert "NULLS" not in understand("SELECT nvl(a, 1) FROM s.t ORDER BY a").sql
    assert "arr[1]" in understand("SELECT nvl(arr[1], 1) FROM s.t").sql


def test_in_changes_and_views(shop):
    rows(shop, "CREATE VIEW sales.v AS SELECT id, nvl(city, 'none') AS city FROM sales.orders")
    assert rows(shop, "SELECT nvl(city, 'x') FROM sales.v WHERE id = 1") == [["Metz"]]
    rows(shop, "UPDATE sales.orders SET amount = nvl(NULL, 99) WHERE trunc(day, 'MM') = DATE '2026-01-01'")
    assert rows(shop, "SELECT id FROM sales.orders WHERE amount = 99") == [["1"]]
    rows(shop, "DELETE FROM sales.orders WHERE nvl(amount, 0) = 99")
    rows(shop, "INSERT INTO TABLE sales.orders SELECT 9, nvl(NULL, 'Nancy'), 1, to_date('2026-03-01')")
    assert rows(shop, "SELECT count(*) FROM sales.orders") == [["3"]]


def test_other_ways_to_write_a_query(shop):
    assert rows(shop, "SELECT id, explode(array(1, 2)) AS n FROM sales.orders WHERE id = 1") == [
        ["1", "1"],
        ["1", "2"],
    ]
    assert rows(
        shop, "SELECT id, n FROM sales.orders LATERAL VIEW explode(array(5)) t AS n WHERE id = 1"
    ) == [["1", "5"]]
    assert rows(shop, "SELECT id FROM sales.orders a LEFT ANTI JOIN (SELECT 1 AS id) b USING (id)")
    assert understand("SELECT * FROM s.t WHERE city = :city").params == {"city"}
    assert translate("this is no SQL at all") is None


def test_older_versions(shop):
    rows(shop, "DELETE FROM sales.orders WHERE id = 1")
    history = sql(shop, "DESCRIBE HISTORY sales.orders")
    assert [row[3] for row in history["rows"]] == ["delete", "upload"]
    first = history["rows"][-1][0]
    assert rows(shop, f"SELECT count(*) FROM sales.orders VERSION AS OF {first}") == [["3"]]
    rows(shop, f"RESTORE TABLE sales.orders TO VERSION AS OF {first}")
    assert rows(shop, "SELECT count(*) FROM sales.orders") == [["3"]]
    assert "has no version" in error(shop, "RESTORE TABLE sales.orders TO VERSION AS OF 5")


def test_the_gate_still_holds(shop):
    for query in (
        "SELECT nvl(getenv('HOME'), 1)",
        "SELECT nvl(a, 1) FROM read_csv('/etc/passwd')",
        "SELECT nvl(1, 2) FROM duckdb_settings()",
        "SELECT * FROM csv.`/etc/passwd`",
        "SELECT nvl(1, 2) FROM information_schema.settings",
    ):
        error(shop, query)


# Statements


def test_create_a_table_with_columns(shop):
    made = sql(
        shop,
        """CREATE TABLE sales.people (
             id BIGINT NOT NULL COMMENT 'the key', name STRING, tags ARRAY<STRING>, score DECIMAL(5, 2),
             home STRUCT<city: STRING, zip: INT>
           ) USING DELTA PARTITIONED BY (id) COMMENT 'Who buys'""",
    )
    assert (made["status"], made["kind"]) == ("done", "make"), made["error"]
    assert made["left_out"] == ["COMMENT of a column", "PARTITIONED BY"]
    rows(shop, "INSERT INTO sales.people (id, name) VALUES (1, 'Ada')")
    assert rows(shop, "SELECT id, name, score FROM sales.people") == [["1", "Ada", None]]
    assert "NOT NULL" in error(shop, "INSERT INTO sales.people (name) VALUES ('Bo')")
    assert shop.get("/api/schemas/sales/tables/people").json()["description"] == "Who buys"
    again = sql(shop, "CREATE TABLE IF NOT EXISTS sales.people (id INT)")
    assert again["status"] == "done" and "already there" in again["nothing"]
    assert "already exists" in error(shop, "CREATE TABLE sales.people (id INT)")
    rows(shop, "CREATE OR REPLACE TABLE sales.people (n INT)")
    assert rows(shop, "SELECT * FROM sales.people") == []


@pytest.mark.parametrize(
    "columns",
    ["(id)", "()", "(a INT DEFAULT 5)", "(a INT, A INT)", "(a INT) AS SELECT 1", "(a INT) LOCATION 's3://x'"],
)
def test_columns_that_do_not_work(shop, columns):
    error(shop, f"CREATE TABLE sales.new {columns}")
    assert "new" not in app.state.lake.tables("sales")


def test_alter(shop):
    rows(shop, "ALTER TABLE sales.orders ADD COLUMNS (note STRING COMMENT 'x', points INT)")
    rows(shop, "ALTER TABLE sales.orders RENAME COLUMN note TO remark")
    rows(shop, "ALTER TABLE sales.orders ALTER COLUMN points TYPE BIGINT")
    rows(shop, "ALTER TABLE sales.orders DROP COLUMN amount")
    assert [row[0] for row in rows(shop, "DESCRIBE sales.orders")] == [
        "id",
        "city",
        "day",
        "remark",
        "points",
    ]
    rows(shop, "COMMENT ON TABLE sales.orders IS 'It''s all'")
    rows(shop, "ALTER TABLE sales.orders RENAME TO old_orders")
    assert "no table called orders" in error(shop, "SELECT * FROM sales.orders")
    page = shop.get("/api/schemas/sales/tables/old_orders").json()
    assert page["description"] == "It's all" and page["row_count"] == 3
    assert len(shop.get("/api/schemas/sales/tables/old_orders/versions").json()["versions"]) == 1
    assert sql(shop, "ALTER TABLE IF EXISTS sales.gone ADD COLUMN a INT")["status"] == "done"
    for query, said in {
        "ALTER TABLE sales.old_orders RENAME TO other.t": "stays in its schema",
        "ALTER TABLE sales.old_orders RENAME TO _x": "lowercase",
        "ALTER TABLE sales.old_orders SET TBLPROPERTIES ('a' = 'b')": "ALTER TABLE can do this",
        "ALTER TABLE sales.old_orders DROP COLUMN nope": "nope",
        "ALTER TABLE sales.old_orders ADD COLUMN a INT NOT NULL": "NOT NULL",
        "ALTER TABLE sales.gone ADD COLUMN a INT": "no table called gone",
    }.items():
        assert said in error(shop, query), query


MERGE = """MERGE INTO sales.orders AS t
USING (SELECT * FROM sales.news WHERE nvl(id, 0) > 0) AS s -- the news
ON t.id = s.id
WHEN MATCHED AND CASE WHEN s.amount = 0 THEN true ELSE false END THEN DELETE
WHEN MATCHED THEN UPDATE SET t.amount = s.amount, city = nvl(s.city, t.city)
WHEN NOT MATCHED THEN INSERT (id, city, amount) VALUES (s.id, coalesce(s.city, 'none'), s.amount)"""


def test_merge(shop):
    make_table(shop, "sales", "news", b"id,city,amount\n1,,0\n2,,25\n7,,70\n")
    merged = sql(shop, MERGE)
    assert (merged["status"], merged["row_count"]) == ("done", 3), merged["error"]
    query = "SELECT id, city, amount FROM sales.orders ORDER BY id"
    assert rows(shop, query) == [["2", "Lyon", "25"], ["3", "Lyon", "30"], ["7", "none", "70"]]
    rows(
        shop,
        """MERGE INTO sales.orders t USING (SELECT 2 AS id, 'Pau' AS city, 1 AS amount, NULL::DATE AS day) s
           ON t.id = s.id WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *
           WHEN NOT MATCHED BY SOURCE THEN DELETE;""",
    )
    assert rows(shop, query) == [["2", "Pau", "1"]]


@pytest.mark.parametrize(
    "query",
    [
        "MERGE INTO sales.orders t USING sales.orders s ON t.id = s.id",
        "MERGE INTO sales.orders t USING sales.orders s ON t.id = s.id WHEN MATCHED THEN DROP",
        "MERGE INTO sales.orders t USING closed.x s ON t.id = s.id WHEN MATCHED THEN DELETE",
        "MERGE INTO sales.orders t USING sales.orders s ON (SELECT a FROM closed.x) WHEN MATCHED THEN DELETE",
        "MERGE INTO sales.orders t USING sales.orders s ON getenv('HOME') = '' WHEN MATCHED THEN DELETE",
        "MERGE INTO sales.orders t USING sales.orders s ON 1) OR (1=1 WHEN MATCHED THEN DELETE",
        "MERGE INTO sales.orders t USING read_csv('/etc/passwd') s ON true WHEN MATCHED THEN DELETE",
        "MERGE INTO sales.orders t USING sales.orders s ON true "
        "WHEN MATCHED THEN UPDATE SET amount = (SELECT 1 FROM closed.x)",
    ],
)
def test_merge_that_must_not_run(shop, query):
    error(shop, query)
    assert rows(shop, "SELECT count(*) FROM sales.orders") == [["3"]]


def test_rights(shop, person):
    bob = person("bob", "editor")
    for query in (
        "MERGE INTO sales.orders t USING sales.orders s ON t.id = s.id WHEN MATCHED THEN DELETE",
        "ALTER TABLE sales.orders ADD COLUMN a INT", "ALTER TABLE sales.orders RENAME TO b",
        "TRUNCATE TABLE sales.orders", "DROP TABLE IF EXISTS sales.orders", "DROP SCHEMA sales",
        "CREATE TABLE IF NOT EXISTS sales.orders (a INT)", "UNDROP TABLE sales.orders",
        "DESCRIBE HISTORY sales.orders",
        "COMMENT ON TABLE sales.orders IS 'x'", "EXPLAIN SELECT * FROM sales.orders",
        "USE sales; SELECT * FROM orders",
        "RESTORE TABLE sales.orders TO VERSION AS OF 1", "SHOW COLUMNS IN sales.orders",
    ):  # fmt: skip
        said = error(bob, query)
        assert "does not exist, or you don't have access" in said, (query, said)
    assert rows(bob, "SHOW TABLES") == [] and rows(bob, "SELECT * FROM information_schema.columns") == []
    assert "editor role" in error(person("vic", "viewer"), "CREATE SCHEMA mine")


def test_schemas(shop):
    rows(shop, "CREATE SCHEMA IF NOT EXISTS lab COMMENT 'To try things'")
    assert "already there" in sql(shop, "CREATE SCHEMA IF NOT EXISTS lab")["nothing"]
    assert "already taken" in error(shop, "CREATE DATABASE lab")
    assert rows(shop, "SHOW SCHEMAS") == [["lab"], ["sales"]]
    assert rows(shop, "SELECT comment FROM information_schema.schemata WHERE schema_name = 'lab'") == [
        ["To try things"]
    ]
    rows(shop, "DROP SCHEMA lab")
    assert "no schema" in sql(shop, "DROP SCHEMA IF EXISTS lab")["nothing"]
    assert "Delete the tables" in error(shop, "DROP SCHEMA sales")
    assert "lowercase" in error(shop, "CREATE SCHEMA `my lab`")


def test_show_and_information_schema(shop):
    rows(shop, "CREATE VIEW sales.big AS SELECT id FROM sales.orders WHERE amount > 15")
    assert rows(shop, "SHOW TABLES IN sales") == [["sales", "big", "view"], ["sales", "orders", "table"]]
    assert rows(shop, "SHOW TABLES IN sales LIKE 'o*'") == [["sales", "orders", "table"]]
    assert rows(shop, "SHOW VIEWS") == [["sales", "big", "view"]]
    assert [row[0] for row in rows(shop, "SHOW COLUMNS IN sales.orders")] == ["id", "city", "amount", "day"]
    columns = "SELECT table_name, column_name FROM information_schema.columns WHERE data_type = 'BIGINT'"
    columns += " ORDER BY ALL"
    assert rows(shop, columns) == [["big", "id"], ["orders", "amount"], ["orders", "id"]]
    assert "amount > 15" in rows(shop, "SELECT view_definition FROM information_schema.views")[0][0]
    assert "different for each person" in error(
        shop, "CREATE VIEW sales.x AS SELECT * FROM information_schema.tables"
    )
    assert "can't run this" in error(shop, "SHOW ALL TABLES")


def test_explain_and_truncate(shop):
    plan = sql(shop, "EXPLAIN SELECT city FROM sales.orders WHERE id > 1")
    assert plan["kind"] == "explain" and any("id > 1" in row[0] or "id>1" in row[0] for row in plan["rows"])
    assert sql(shop, "TRUNCATE TABLE sales.orders")["row_count"] == 3
    assert "can't run this" in error(shop, "EXPLAIN DELETE FROM sales.orders")


# Several at once


def test_scripts(shop):
    result = sql(
        shop,
        """-- one; two
        USE sales;
        CREATE TABLE a AS SELECT 'x;y' AS s;
        INSERT INTO a VALUES ('z');
        WITH orders AS (SELECT 1 AS one) SELECT a.s, one FROM a, orders ORDER BY s;""",
    )
    assert result["status"] == "done", result["error"]
    assert result["rows"] == [["x;y", "1"], ["z", "1"]]
    assert [step["kind"] for step in result["steps"]] == ["use", "create", "insert", "select"]
    rows(
        shop,
        "USE sales; CREATE VIEW v AS SELECT * FROM sales.a; "
        "SELECT v.s FROM v JOIN sales.orders o ON o.id = 1",
    )
    assert "Write it as schema.table" in error(shop, "USE sales; CREATE VIEW w AS SELECT * FROM a")
    failed = error(shop, "INSERT INTO sales.a VALUES ('kept'); SELECT nope FROM sales.a")
    assert failed.startswith("Statement 2 of 2: ")
    assert rows(shop, "SELECT count(*) FROM sales.a WHERE s = 'kept'") == [["1"]]
    assert "run together with it" in error(shop, "USE sales")
    assert "Write it as schema.table" in error(shop, "DROP TABLE a")


def test_split():
    assert split("SELECT 1") == ["SELECT 1"]
    assert split("SELECT 'é;'; ; -- ;\n SELECT 2 /* ; */;") == ["SELECT 'é;'", " -- ;\n SELECT 2 /* ; */"]


def test_a_script_is_not_one_query():
    with pytest.raises(LakeError, match="one statement"):
        understand("SELECT 1; SELECT 2")


@pytest.mark.parametrize(
    ("sql", "says"),
    [
        ("OPTIMIZE a.b", "isn't needed"),
        ("GRANT SELECT ON TABLE a.b TO x", "page in the catalog"),
        ("vacuum a.b", "Backups page"),
    ],
)
def test_says_why_not(sql, says):
    with pytest.raises(LakeError, match=says):
        understand(sql)
