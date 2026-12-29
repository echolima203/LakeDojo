# Shared tables test

Checks that DuckDB and Spark can create, change and read the same Apache
Iceberg tables. LakeDojo depends on this: DuckDB is the default engine and
Spark is the optional one for large data.

## Run it

You need Docker, Java 17 or later, and Python 3.11.

```sh
docker compose up -d
pip install -r requirements.txt
pytest
docker compose down
```

The first run downloads the Iceberg libraries for Spark and the DuckDB
extensions. To use Spark libraries already on disk, set `SPARK_JARS` to a
comma-separated list of files.

## Result, 28 December 2026

All 9 tests pass on a local machine with DuckDB 2.0.1, Spark 3.5.6, Iceberg
1.12.0 and SeaweedFS 4.59.

- Each engine reads, updates and deletes rows in tables made by the other.
- Neither engine needs special table options.
- Rows added by both engines at the same time are all kept.
- If both change the same row at the same time, DuckDB gets a "409 Conflict"
  error when it commits second. The server must catch it and offer a retry.

Not tested yet: tables in Amazon S3 with AWS Glue, Spark on Amazon EMR
Serverless, Spark committing second in a conflict, large tables, and access
rights.
