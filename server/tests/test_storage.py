"""Files in the cloud. The storage of the other tests plays Amazon S3. Azure needs azure.yml."""

import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import boto3
import duckdb
import pytest
from azure.core.exceptions import AzureError, ResourceExistsError
from azure.storage.blob import ContainerClient, ContainerSasPermissions, generate_container_sas

from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run
from .test_table_files import workbook

# The account that every copy of the emulator has. It is in Microsoft's documentation.
AZURE_KEY = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
AZURE = {"host": "127.0.0.1", "port": 51000, "username": "devstoreaccount1", "encryption": "none"}


def parquet(query: str) -> bytes:
    file = f"/tmp/{uuid.uuid4().hex}.parquet"
    duckdb.sql(f"COPY ({query}) TO '{file}' (FORMAT parquet)")
    with open(file, "rb") as made:
        content = made.read()
    os.unlink(file)
    return content


def files() -> dict[str, bytes]:
    return {
        "shared/sales/2025.csv": b"id,city,total\n1,Metz,10.5\n2,Lyon,20\n",
        "shared/sales/2026.csv": b"id,city,total,note\n3,Lille,30,new\n",
        "shared/log.jsonl": b'{"id": 1, "tags": ["a", "b"]}\n{"id": 2, "tags": []}\n',
        "shared/big/part 1.parquet": parquet("SELECT range AS n, 'x' || range AS t FROM range(50000)"),
        "shared/types.parquet": parquet(
            """SELECT 18446744073709551615::UBIGINT a, 1::UTINYINT b, 'x'::ENUM('x') c, {'k': 1} d,
               '00000000-0000-0000-0000-00000000000a'::UUID e, TIMESTAMP_NS '2026-01-01 10:00:00' f,
               TIME '10:00' g, 5::UTINYINT h, DATE '2026-01-31' i, 1.50::DECIMAL(9, 2) j, true k"""
        ),
        "shared/book.xlsx": workbook(
            First=[["name", "n"], ["a", 1]], Second=[["name", "n"], ["b", 2], ["c", 3]]
        ),
        "shared/readme.md": b"Nothing",
        "shared/empty/": b"",
        "secret/salaries.csv": b"name,pay\nAda,1\n",
    }


@pytest.fixture(scope="session")
def bucket(server) -> dict:
    host, port = os.environ["LAKEDOJO_S3_HOST"].split(":")
    with open(os.environ["LAKEDOJO_S3_SECRET_FILE"]) as file:
        key = file.read().strip()
    s3 = boto3.client(
        "s3",
        endpoint_url=f"http://{host}:{port}",
        aws_access_key_id="lakedojo",
        aws_secret_access_key=key,
        region_name="us-east-1",
    )
    if "archive" not in [one["Name"] for one in s3.list_buckets()["Buckets"]]:
        s3.create_bucket(Bucket="archive")
    for name, content in files().items():
        s3.put_object(Bucket="archive", Key=name, Body=content)
    return {
        "kind": "s3", "host": host, "port": int(port), "username": "lakedojo", "password": key,
        "encryption": "none",
    }  # fmt: skip


@pytest.fixture(scope="session")
def container() -> dict:
    account = f"DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;AccountKey={AZURE_KEY};"
    client = ContainerClient.from_connection_string(
        f"{account}BlobEndpoint=http://127.0.0.1:51000/devstoreaccount1;", "archive", retry_total=0
    )
    try:
        client.create_container()
    except ResourceExistsError:
        pass
    except AzureError:
        pytest.skip("tests/azure.yml is not running")
    for name, content in files().items():
        client.upload_blob(name, content, overwrite=True)
    return AZURE | {"kind": "azure", "password": AZURE_KEY}


@pytest.fixture(params=["bucket", "container"])
def place(request, admin) -> dict:
    settings = request.getfixturevalue(request.param) | {"name": "archive", "database": "archive/shared"}
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=settings)
    assert reply.status_code == 201, reply.text
    return settings


def read(admin, path: str, what: str = "*") -> dict:
    return sql(admin, f"SELECT {what} FROM remote_files('archive', '{path}')")


def test_only_working_connections_are_saved(admin, place):
    def refused(**change) -> str:
        reply = admin.post("/api/connections", json=place | {"name": "other"} | change)
        assert reply.status_code == 422 and "Can't connect to other" in reply.text
        assert place["password"] not in reply.text
        return reply.json()["detail"]

    other = "QUJD" if place["kind"] == "azure" else "wrong"
    assert "key" in refused(password=other)
    assert "with this name" in refused(database="nothing-here")
    refused(port=1)


def test_files_and_folders(admin, place):
    tables = admin.get("/api/connections/archive/tables").json()
    assert [(t["schema"], t["name"], t["short"]) for t in tables] == [
        ("", "book.xlsx", "book"),
        ("", "log.jsonl", "log"),
        ("", "types.parquet", "types"),
        ("big", "part 1.parquet", "part 1"),
        ("sales", "*.csv", "sales"),
        ("sales", "2025.csv", "2025"),
        ("sales", "2026.csv", "2026"),
    ]
    shown = admin.get("/api/connections/archive/preview", params={"schema": "sales", "table": "*.csv"}).json()
    assert [c["name"] for c in shown["columns"]] == ["id", "city", "total", "note"]
    assert shown["rows"] == [
        ["1", "Metz", "10.5", None],
        ["2", "Lyon", "20.0", None],
        ["3", "Lille", "30.0", "new"],
    ]
    big = admin.get("/api/connections/archive/preview", params={"schema": "big", "table": "part 1.parquet"})
    assert len(big.json()["rows"]) == 50


def test_reading(admin, place):
    assert read(admin, "big/part 1.parquet", "count(*), sum(n)")["rows"] == [["50000", "1249975000"]]
    assert read(admin, "**/*.csv", "count(*)")["rows"] == [["3"]]
    assert read(admin, "log.jsonl")["rows"] == [["1", '["a","b"]'], ["2", "[]"]]
    assert read(admin, "book.xlsx")["rows"] == [["a", "1"]]
    assert read(admin, "book.xlsx#Second", "sum(n)")["rows"] == [["5"]]
    types = read(admin, "types.parquet")
    assert types["error"] is None
    assert types["rows"] == [
        ["18446744073709551615", "1", "x", '{"k":1}', "00000000-0000-0000-0000-00000000000a",
         "2026-01-01 10:00:00", "10:00:00", "5", "2026-01-31", "1.50", "true"]
    ]  # fmt: skip
    assert sql(admin, "FROM remote_query('archive', 'sales/2025.csv')")["row_count"] == 2


def test_stays_in_the_folder(admin, place):
    for path in (
        "../secret/salaries.csv",
        "sales/../../secret/salaries.csv",
        "s3://archive/secret/salaries.csv",
        "az://archive/secret/salaries.csv",
        "/etc/passwd.csv",
        "sales/2025.csv?s3_endpoint=example.com",
        "sales/2025.csv''); SELECT 1; --.csv",
        "readme.md",
        "nothing.csv",
        "nothing.xlsx",
        "book.xlsx#Third",
        "*.xlsx",
        "",
    ):
        result = read(admin, path)
        assert result["status"] == "failed" and result["error"].startswith("archive: "), (path, result)
        assert place["password"] not in result["error"]


def test_copied_by_a_job(admin, place):
    make_schema(admin)
    for path, rows in (("sales/*.csv", 3), ("types.parquet", 1)):
        copy = f"CREATE OR REPLACE TABLE sales.files AS SELECT * FROM remote_files('archive', '{path}')"
        assert run(admin, job(admin, item(admin, f"Copy {rows}", copy)))["error"] is None
        assert admin.get("/api/schemas/sales/tables/files").json()["row_count"] == rows


def test_signature_for_reading_only(admin, container):
    signature = generate_container_sas(
        "devstoreaccount1",
        "archive",
        AZURE_KEY,
        permission=ContainerSasPermissions(read=True, list=True),
        expiry=datetime.now(UTC) + timedelta(hours=1),
    )
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    settings = container | {"name": "archive", "database": "archive", "password": f"?{signature}"}
    assert admin.post("/api/connections", json=settings).status_code == 201
    assert read(admin, "shared/sales/2025.csv")["row_count"] == 2
    assert "sig=" not in (read(admin, "shared/nothing.csv")["error"] or "")


def test_stop(admin, bucket, monkeypatch):
    """A slow server, here one that never answers after the first bytes."""
    from lakedojo import remote_storage

    monkeypatch.setattr(remote_storage.Session, "read", lambda self, query: _wait(self) or iter(()))

    def _wait(session):
        while not session._stopped:
            time.sleep(0.05)
        raise remote_storage.RemoteError("stopped")

    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    admin.post("/api/connections", json=bucket | {"name": "archive", "database": "archive/shared"})
    run_id, done = str(uuid.uuid4()), {}
    body = {"id": run_id, "sql": "FROM remote_files('archive', 'log.jsonl')"}
    thread = threading.Thread(target=lambda: done.update(admin.post("/api/runs", json=body).json()))
    thread.start()
    time.sleep(0.7)
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    thread.join(10)
    assert done["status"] == "stopped"
