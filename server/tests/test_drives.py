"""Folders in Google Drive and SharePoint, with a stand-in for both."""

import glob
import json
import tempfile

import pytest

from lakedojo import google_account, remote_drives
from lakedojo.main import app

from .fake_drives import FakeDrives
from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run
from .test_storage import parquet, read
from .test_table_files import workbook

BUDGET = workbook(First=[["name", "n"], ["a", 1]], Second=[["name", "n"], ["b", 2], ["c", 3]])


@pytest.fixture(scope="session")
def drives():
    fake = FakeDrives(
        {
            "sales/2025.csv": b"id,city\n1,Metz\n2,Lyon\n",
            "sales/2026.csv": b"id,city,note\n3,Lille,new\n",
            "sales/old/2024.csv": b"id,city\n4,Nancy\n",
            "Budget 2026.gsheet": BUDGET,
            "book.xlsx": BUDGET,
            "numbers.parquet": parquet("SELECT range AS n FROM range(50000)"),
            "notes.docx": b"PK",
        }
    )
    yield fake
    fake.close()


@pytest.fixture
def addresses(drives, monkeypatch):
    monkeypatch.setattr(google_account, "TOKEN", f"{drives.address}google-token")
    monkeypatch.setattr(remote_drives, "GOOGLE_DRIVE", f"{drives.address}google/")
    monkeypatch.setattr(remote_drives, "MICROSOFT_TOKEN", drives.address + "{}/token")
    monkeypatch.setattr(remote_drives, "MICROSOFT_GRAPH", f"{drives.address}graph/")


@pytest.fixture(params=["gdrive", "sharepoint"])
def folder(request, admin, drives, addresses) -> dict:
    settings = {
        "gdrive": {
            "host": "www.googleapis.com",
            "database": "https://drive.google.com/drive/folders/root0000000?usp=sharing",
            "username": "lake@example.com",
            "password": drives.google_key(),
        },
        "sharepoint": {
            "host": "graph.microsoft.com",
            "database": "https://company.sharepoint.com/sites/Finance/Shared%20Documents/My%20reports",
            "username": "0000-app",
            "password": "right-secret",
        },
    }[request.param] | {"name": "archive", "kind": request.param, "port": 443, "encryption": "verified"}
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=settings)
    assert reply.status_code == 201, reply.text
    return settings


def test_only_working_connections_are_saved(admin, folder, drives):
    def refused(**change) -> str:
        reply = admin.post("/api/connections", json=folder | {"name": "other"} | change)
        assert reply.status_code == 422, reply.text
        return reply.json()["detail"]

    if folder["kind"] == "gdrive":
        assert "whole JSON file" in refused(password="{}")
        assert "another service account" in refused(username="someone@example.com")
        assert "not shared with lake@example.com" in refused(database="missing-folder")
        assert "link of the folder" in refused(database="My reports")
    else:
        assert "secret is wrong" in refused(password="wrong")
        assert "its tenant ID" in refused(username="0000-app@other")
        assert "address of the folder" in refused(database="https://example.com/sites/Finance/Documents")
        site = "https://company.sharepoint.com/sites/Finance"
        assert "This site has: Documents" in refused(database=site)
        assert "no document library Nothing" in refused(database=f"{site}/Nothing")
        assert "does not exist" in refused(database=f"{site}/Documents/Nothing")
        # As a browser shows an open folder.
        inside = "%2Fsites%2FFinance%2FShared%20Documents%2FMy%20reports"
        shown = f"{site}/Shared%20Documents/Forms/AllItems.aspx?id={inside}&viewid=1"
        reply = admin.post("/api/connections", json=folder | {"name": "same", "database": shown})
        assert reply.status_code == 201, reply.text


def test_files_and_folders(admin, folder, drives):
    drives.busy = 1
    tables = admin.get("/api/connections/archive/tables").json()
    assert [(t["schema"], t["name"], t["short"]) for t in tables] == [
        ("", "Budget 2026.gsheet", "Budget 2026"),
        ("", "book.xlsx", "book"),
        ("", "numbers.parquet", "numbers"),
        ("sales", "*.csv", "sales"),
        ("sales", "2025.csv", "2025"),
        ("sales", "2026.csv", "2026"),
        ("sales/old", "2024.csv", "2024"),
    ]
    place = {"schema": "", "table": "Budget 2026.gsheet"}
    assert admin.get("/api/connections/archive/preview", params=place).json()["rows"] == [["a", "1"]]


def downloads() -> list[str]:
    return glob.glob(f"{tempfile.gettempdir()}/lakedojo-*/[0-9]*")


def test_reading(admin, folder):
    before = set(downloads())
    assert read(admin, "sales/*.csv", "id, note")["rows"] == [["1", None], ["2", None], ["3", "new"]]
    assert read(admin, "**/*.csv", "count(*)")["rows"] == [["4"]]
    assert read(admin, "numbers.parquet", "count(*), sum(n)")["rows"] == [["50000", "1249975000"]]
    assert read(admin, "Budget 2026.gsheet#Second", "sum(n)")["rows"] == [["5"]]
    for path in ("sales/nothing.csv", "notes.docx", "../x.csv", "/etc/passwd.csv", "numbers.parquet?x=1"):
        result = read(admin, path)
        assert result["status"] == "failed" and result["error"].startswith("archive: "), (path, result)
    # Nothing that was downloaded stays behind.
    assert set(downloads()) <= before


def test_copied_by_a_job(admin, folder):
    make_schema(admin)
    copy = "CREATE OR REPLACE TABLE sales.files AS SELECT * FROM remote_files('archive', 'sales/*.csv')"
    assert run(admin, job(admin, item(admin, "Copy", copy)))["error"] is None
    assert admin.get("/api/schemas/sales/tables/files").json()["row_count"] == 3


def test_a_link_of_one_sheet(admin, drives, addresses):
    (key,) = [key for key, node in drives.nodes.items() if node["name"] == "Budget 2026.gsheet"]
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    settings = {
        "name": "budget", "kind": "gdrive", "host": "www.googleapis.com", "port": 443,
        "database": f"https://docs.google.com/spreadsheets/d/{key}/edit#gid=0",
        "username": "lake@example.com", "password": json.dumps(json.loads(drives.google_key()), indent=2),
        "encryption": "verified",
    }  # fmt: skip
    assert admin.post("/api/connections", json=settings).status_code == 201
    assert [t["name"] for t in admin.get("/api/connections/budget/tables").json()] == ["Budget 2026.gsheet"]
    assert sql(admin, "FROM remote_files('budget', 'Budget 2026.gsheet')")["rows"] == [["a", "1"]]
