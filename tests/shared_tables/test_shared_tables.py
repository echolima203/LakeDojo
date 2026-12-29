"""Can DuckDB and Spark create, change and read the same Iceberg tables?

Run it as described in README.md. Every table is written by one engine and
checked from the other, because reading your own writes proves nothing here.
"""

import os
from datetime import date, datetime
from decimal import Decimal

import duckdb
import pytest
from pyspark.sql import SparkSession

KEY, SECRET = "local-test-key", "local-test-secret"
S3, CATALOG, BUCKET = "localhost:8333", "http://localhost:8181", "lake"

# Match the Spark version that Amazon EMR Serverless offers through Spark Connect.
PACKAGES = (
    "org.apache.iceberg:iceberg-spark-runtime-3.5_2.12:1.12.0,"
    "org.apache.iceberg:iceberg-aws-bundle:1.12.0"
)


@pytest.fixture(scope="session")
def spark():
    os.environ["AWS_REGION"] = "us-east-1"
    c = "spark.sql.catalog.lake"
    builder = (
        SparkSession.builder.master("local[2]")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.sql.session.timeZone", "UTC")
        .config(
            "spark.sql.extensions",
            "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
        )
        .config(c, "org.apache.iceberg.spark.SparkCatalog")
        .config(f"{c}.type", "rest")
        .config(f"{c}.uri", CATALOG)
        .config(f"{c}.warehouse", f"s3://{BUCKET}")
        .config(f"{c}.credential", f"{KEY}:{SECRET}")
        .config(f"{c}.oauth2-server-uri", f"{CATALOG}/v1/oauth/tokens")
        .config(f"{c}.io-impl", "org.apache.iceberg.aws.s3.S3FileIO")
        .config(f"{c}.s3.endpoint", f"http://{S3}")
        .config(f"{c}.s3.path-style-access", "true")
        .config(f"{c}.s3.access-key-id", KEY)
        .config(f"{c}.s3.secret-access-key", SECRET)
        .config(f"{c}.client.region", "us-east-1")
        # Always look at the catalog, so that DuckDB's changes are seen at once.
        .config(f"{c}.cache-enabled", "false")
    )
    # Set SPARK_JARS to a comma-separated list to use jars already on disk.
    if jars := os.environ.get("SPARK_JARS"):
        builder = builder.config("spark.jars", jars)
    else:
        builder = builder.config("spark.jars.packages", PACKAGES)
    session = builder.getOrCreate()
    session.sql("CREATE NAMESPACE IF NOT EXISTS lake.shared")
    yield session
    session.stop()


@pytest.fixture(scope="session")
def duck(spark):
    con = duckdb.connect()
    for ext in ("httpfs", "iceberg"):
        con.sql(f"INSTALL {ext}")
        con.sql(f"LOAD {ext}")
    con.sql("SET TimeZone = 'UTC'")
    con.sql(
        f"""CREATE SECRET files (TYPE s3, KEY_ID '{KEY}', SECRET '{SECRET}',
            ENDPOINT '{S3}', URL_STYLE 'path', USE_SSL false)"""
    )
    con.sql(
        f"""CREATE SECRET tables (TYPE iceberg, CLIENT_ID '{KEY}',
            CLIENT_SECRET '{SECRET}',
            OAUTH2_SERVER_URI '{CATALOG}/v1/oauth/tokens')"""
    )
    con.sql(
        f"""ATTACH 's3://{BUCKET}' AS lake
            (TYPE iceberg, ENDPOINT '{CATALOG}', SECRET tables)"""
    )
    return con


@pytest.fixture
def table(spark, request):
    name = f"lake.shared.{request.node.name.removeprefix('test_')}"
    spark.sql(f"DROP TABLE IF EXISTS {name}")
    return name


def from_spark(spark, query):
    return [tuple(r) for r in spark.sql(query).collect()]


def from_duck(duck, query):
    return duck.sql(query).fetchall()


def test_spark_creates_duckdb_reads(spark, duck, table):
    spark.sql(f"CREATE TABLE {table} (id INT, name STRING) USING iceberg")
    spark.sql(f"INSERT INTO {table} VALUES (1, 'a'), (2, 'b')")
    assert from_duck(duck, f"SELECT * FROM {table} ORDER BY id") == [(1, "a"), (2, "b")]


def test_duckdb_creates_spark_reads(spark, duck, table):
    duck.sql(f"CREATE TABLE {table} (id INTEGER, name VARCHAR)")
    duck.sql(f"INSERT INTO {table} VALUES (1, 'a'), (2, 'b')")
    assert from_spark(spark, f"SELECT * FROM {table} ORDER BY id") == [(1, "a"), (2, "b")]


def test_both_change_the_same_table(spark, duck, table):
    query = f"SELECT * FROM {table} ORDER BY id"
    # DuckDB refuses to change a table that is explicitly set to copy-on-write.
    spark.sql(
        f"""CREATE TABLE {table} (id INT, name STRING) USING iceberg TBLPROPERTIES (
            'format-version'='2', 'write.update.mode'='merge-on-read',
            'write.delete.mode'='merge-on-read', 'write.merge.mode'='merge-on-read')"""
    )
    spark.sql(f"INSERT INTO {table} VALUES (1, 'a'), (2, 'b'), (3, 'c')")

    duck.sql(f"UPDATE {table} SET name = 'duck' WHERE id = 1")
    duck.sql(f"DELETE FROM {table} WHERE id = 2")
    duck.sql(f"INSERT INTO {table} VALUES (4, 'd')")
    assert from_spark(spark, query) == [(1, "duck"), (3, "c"), (4, "d")]

    spark.sql(f"UPDATE {table} SET name = 'spark' WHERE id = 3")
    spark.sql(f"DELETE FROM {table} WHERE id = 1")
    assert from_duck(duck, query) == [(3, "spark"), (4, "d")]


def test_column_types_survive(spark, duck, table):
    columns = "i BIGINT, d DOUBLE, m DECIMAL(12,2), b BOOLEAN, dt DATE, ts TIMESTAMP, s {}"
    values = "9007199254740993, 1.5, 12.34, true, DATE '2026-12-28', TIMESTAMP '2026-12-28 10:00:00', 'é漢'"
    nulls = "NULL, NULL, NULL, NULL, NULL, NULL, NULL"
    expected = (
        9007199254740993, 1.5, Decimal("12.34"), True,
        date(2026, 12, 28), datetime(2026, 12, 28, 10), "é漢",
    )
    duck.sql(f"CREATE TABLE {table} ({columns.format('VARCHAR')})")
    duck.sql(f"INSERT INTO {table} VALUES ({values}), ({nulls})")
    rows = from_spark(spark, f"SELECT * FROM {table} ORDER BY i NULLS LAST")
    assert rows == [expected, (None,) * 7]


def test_partitioned_table(spark, duck, table):
    spark.sql(
        f"CREATE TABLE {table} (id INT, day DATE) USING iceberg PARTITIONED BY (day)"
    )
    spark.sql(f"INSERT INTO {table} VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-02')")
    duck.sql(f"INSERT INTO {table} VALUES (3, DATE '2026-01-02')")
    query = f"SELECT id FROM {table} WHERE day = DATE '2026-01-02' ORDER BY id"
    assert from_duck(duck, query) == from_spark(spark, query) == [(2,), (3,)]


def test_new_column_is_seen(spark, duck, table):
    query = f"SELECT id, note FROM {table} ORDER BY id"
    duck.sql(f"CREATE TABLE {table} (id INTEGER)")
    duck.sql(f"INSERT INTO {table} VALUES (1)")
    spark.sql(f"ALTER TABLE {table} ADD COLUMN note STRING")
    spark.sql(f"INSERT INTO {table} VALUES (2, 'new')")
    assert from_duck(duck, query) == from_spark(spark, query) == [(1, None), (2, "new")]


def test_default_settings_are_enough(spark, duck, table):
    """Tables made by either engine need no special options to be changed by the other."""
    query = f"SELECT * FROM {table} ORDER BY id"
    spark.sql(f"CREATE TABLE {table} (id INT, name STRING) USING iceberg")
    spark.sql(f"INSERT INTO {table} VALUES (1, 'a'), (2, 'b')")
    duck.sql(f"UPDATE {table} SET name = 'duck' WHERE id = 1")
    assert from_spark(spark, query) == [(1, "duck"), (2, "b")]

    spark.sql(f"DROP TABLE {table}")
    duck.sql(f"CREATE TABLE {table} (id INTEGER, name VARCHAR)")
    duck.sql(f"INSERT INTO {table} VALUES (1, 'a'), (2, 'b')")
    spark.sql(f"UPDATE {table} SET name = 'spark' WHERE id = 1")
    assert from_duck(duck, query) == [(1, "spark"), (2, "b")]


def test_adding_rows_at_the_same_time(spark, duck, table):
    duck.sql(f"CREATE TABLE {table} (id INTEGER)")
    duck.sql("BEGIN")
    duck.sql(f"INSERT INTO {table} VALUES (1)")
    spark.sql(f"INSERT INTO {table} VALUES (2)")
    duck.sql("COMMIT")
    assert from_spark(spark, f"SELECT id FROM {table} ORDER BY id") == [(1,), (2,)]


def test_changing_the_same_row_at_the_same_time(spark, duck, table):
    """The slower engine must get an error, not silently overwrite the other."""
    duck.sql(f"CREATE TABLE {table} (id INTEGER, name VARCHAR)")
    duck.sql(f"INSERT INTO {table} VALUES (1, 'a')")
    duck.sql("BEGIN")
    duck.sql(f"UPDATE {table} SET name = 'duck' WHERE id = 1")
    spark.sql(f"UPDATE {table} SET name = 'spark' WHERE id = 1")
    with pytest.raises(duckdb.Error, match="409"):
        duck.sql("COMMIT")
    assert from_duck(duck, f"SELECT * FROM {table}") == [(1, "spark")]
