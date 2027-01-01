"""Backups. The restore replaces everything, also what the other tests left behind."""

import io
import json
import time
import zipfile
from datetime import UTC, datetime

import psycopg
import pytest

from lakedojo import backup_file
from lakedojo.db import connect_options, known_migrations
from lakedojo.main import app
from lakedojo.vault import Vault

from . import test_connections
from .helpers import sign_in
from .test_catalog import make_schema, make_table
from .test_connections import CRM, sql
from .test_jobs import item, job, run

crm, other_database = test_connections.crm, test_connections.other_database


@pytest.fixture(autouse=True)
def folder():
    folder = app.state.backups.folder if hasattr(app.state, "backups") else None
    if folder:
        for old in folder.iterdir():
            old.unlink()
    yield
    for old in app.state.backups.folder.iterdir():
        old.unlink()


def wait(kind: str) -> dict:
    for _ in range(600):
        if (work := app.state.backups.work) and work["kind"] == kind and work["ended"]:
            return work
        time.sleep(0.05)
    raise AssertionError(f"still busy: {app.state.backups.work}")


def back_up(admin) -> str:
    assert admin.post("/api/backups").status_code == 202
    assert wait("backup")["error"] is None
    return admin.get("/api/backups").json()["backups"][0]["name"]


def put_back(admin, name: str, **more) -> dict:
    reply = admin.post(f"/api/backups/files/{name}/restore", json=more)
    assert reply.status_code == 202, reply.text
    return wait("restore")


def test_everything_comes_back(admin, person, crm, browser, python):
    make_schema(admin)
    make_table(admin).raise_for_status()
    odd = """CREATE TABLE sales.odd AS SELECT 1::decimal(20, 3) AS a, now() AS b, DATE '2026-01-02' AS c,
        [1, 2] AS d, {'x': 'é'} AS e, NULL::text AS f, 'a'::blob AS g, uuid() AS h FROM range(3)"""
    assert sql(admin, odd)["status"] == "done"
    assert sql(admin, "CREATE TABLE sales.empty AS SELECT 1 AS n LIMIT 0")["status"] == "done"
    content = bytes(range(256)) * 5000
    admin.post("/api/schemas/sales/files", params={"filename": "a.bin"}, content=content).raise_for_status()
    query = item(admin, "Copy", "SELECT count(*) FROM sales.odd")
    job_id = job(admin, query)
    assert run(admin, job_id)["error"] is None
    person("ann", "viewer")
    before = sql(admin, "SELECT * FROM sales.odd ORDER BY h")["rows"]
    shape = admin.get("/api/schemas/sales/tables/odd").json()["columns"]
    name = back_up(admin)
    shown = admin.get("/api/backups").json()["backups"][0]
    assert (shown["tables"], shown["files"], shown["people"], shown["secrets"]) == (3, 1, 2, "here")

    # Then a lot goes wrong.
    assert sql(admin, "DROP TABLE sales.odd")["status"] == "done"
    assert sql(admin, "DELETE FROM sales.people")["status"] == "done"
    assert sql(admin, "INSERT INTO sales.empty VALUES (1)")["status"] == "done"
    assert sql(admin, "CREATE TABLE sales.new AS SELECT 1 AS n")["status"] == "done"
    make_schema(admin, name="later")
    assert sql(admin, "CREATE TABLE later.t AS SELECT 1 AS n")["status"] == "done"
    admin.delete(f"/api/items/{query}").raise_for_status()
    admin.delete("/api/connections/crm").raise_for_status()
    person("bob", "editor")
    [file] = admin.get("/api/schemas/sales").json()["files"]
    admin.delete(f"/api/schemas/sales/files/{file['id']}").raise_for_status()
    list(app.state.python.run(admin.get("/api/me").json()["id"], 1, "secret = 1"))

    assert put_back(admin, name)["error"] is None
    assert admin.get("/api/me").status_code == 401, "everyone signs in again"
    assert sign_in(admin, "ada").status_code == 200
    assert sql(admin, "SELECT * FROM sales.odd ORDER BY h")["rows"] == before
    assert admin.get("/api/schemas/sales/tables/odd").json()["columns"] == shape
    assert sql(admin, "SELECT count(*) FROM sales.empty")["rows"] == [["0"]]
    assert sql(admin, "SELECT count(*) FROM sales.people")["rows"] != [["0"]]
    assert app.state.lake.schemas() == ["sales"]
    assert app.state.lake.tables("sales") == ["empty", "odd", "people"]
    assert admin.get(f"/api/schemas/sales/files/{file['id']}").content == content
    assert admin.get("/api/connections/crm/tables").status_code == 200
    assert [p["name"] for p in admin.get("/api/users").json()] == ["Ada", "Ann"]
    # Jobs run again, and new things get new numbers.
    assert run(admin, job_id)["error"] is None
    assert item(admin, "New", "SELECT 1") > query
    events = list(app.state.python.run(admin.get("/api/me").json()["id"], 1, "print(secret)"))
    assert "NameError" in json.dumps(events)
    kinds = [b["kind"] for b in admin.get("/api/backups").json()["backups"]]
    assert kinds == ["before-restore", "manual"]


def test_on_another_computer(admin, crm, monkeypatch):
    admin.put(
        "/api/backups/settings", json={"daily": False, "keep": 7, "zone": "UTC", "password": "long enough"}
    ).raise_for_status()
    protected = back_up(admin)
    settings = {"daily": False, "keep": 7, "zone": "UTC", "password": ""}
    admin.put("/api/backups/settings", json=settings).raise_for_status()
    plain = back_up(admin)
    content = (app.state.backups.folder / protected).read_bytes()
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        everything = b"".join(archive.read(name) for name in archive.namelist())
    assert CRM["password"].encode() not in everything
    assert app.state.vault.secret.encode() not in everything

    path = app.state.backups.folder.parent / "other_key"
    path.write_text("another-key " * 4)
    monkeypatch.setenv("LAKEDOJO_VAULT_KEY_FILE", str(path))
    app.state.vault = Vault()
    secrets = {b["name"]: b["secrets"] for b in admin.get("/api/backups").json()["backups"]}
    assert secrets == {protected: "password", plain: "lost"}
    wrong = admin.post(f"/api/backups/files/{protected}/restore", json={"password": "not this one"})
    assert wrong.status_code == 422 and "not the password" in wrong.text
    assert put_back(admin, protected, password="long enough")["error"] is None
    sign_in(admin, "ada")
    assert admin.get("/api/connections/crm/tables").status_code == 200

    assert put_back(admin, plain)["error"] is None
    sign_in(admin, "ada")
    assert "enter it again" in admin.get("/api/connections/crm/tables").text


def test_upload_and_download(admin):
    name = back_up(admin)
    file = admin.get(f"/api/backups/files/{name}")
    assert file.status_code == 200 and name in file.headers["content-disposition"]
    admin.delete(f"/api/backups/files/{name}").raise_for_status()
    assert admin.get(f"/api/backups/files/{name}").status_code == 404
    reply = admin.post("/api/backups/upload", content=file.content)
    assert reply.status_code == 201, reply.text
    [shown] = admin.get("/api/backups").json()["backups"]
    assert (shown["name"], shown["kind"], shown["problem"]) == (reply.json()["name"], "uploaded", None)
    for wrong in (b"hello", b"", file.content[:-100]):
        reply = admin.post("/api/backups/upload", content=wrong)
        assert reply.status_code == 422 and "not a backup" in reply.text
    assert len(list(app.state.backups.folder.iterdir())) == 1


def changed(name: str, change) -> str:
    """The same backup with other parts in it."""
    path = app.state.backups.folder / name
    with zipfile.ZipFile(path) as archive:
        parts = {part: archive.read(part) for part in archive.namelist()}
    about = json.loads(parts["about.json"])
    change(parts, about)
    parts["about.json"] = json.dumps(about).encode()
    other = app.state.backups.new_path("uploaded")
    with zipfile.ZipFile(other, "w") as archive:
        for part, content in parts.items():
            archive.writestr(part, content)
    return other.name


def test_a_failed_restore_changes_nothing(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    assert sql(admin, "CREATE TABLE sales.a AS SELECT 1 AS n")["status"] == "done"
    name = back_up(admin)
    assert sql(admin, "UPDATE sales.a SET n = 2")["status"] == "done"

    def break_last_table(parts, about):
        parts[about["tables"][-1]["file"]] = b"not parquet"

    def break_rows(parts, about):
        parts["database/users"] = b"nonsense\n"

    def newer(parts, about):
        about["migrations"].append("999_future.sql")

    for change, problem in (
        (break_last_table, "as it was before"),
        (break_rows, "as it was before"),
        (newer, "Update LakeDojo first"),
    ):
        assert problem in put_back(admin, changed(name, change))["error"]
        assert sql(admin, "SELECT n FROM sales.a")["rows"] == [["2"]], "and everyone is still signed in"
        assert app.state.lake.tables("sales") == ["a", "people"]
    path = app.state.backups.folder / name
    broken = bytearray(path.read_bytes())
    broken[200] ^= 0xFF
    path.write_bytes(broken)
    assert "damaged" in put_back(admin, name)["error"]
    assert not admin.get("/api/backups/progress").json()["restoring"]


def test_from_an_older_version(admin, monkeypatch):
    """The settings of Shifu had their key as plain text before migration 17."""
    older = known_migrations()[:16]
    name = back_up(admin)

    def change(parts, about):
        about["migrations"] = older
        for later in (
            "backup_settings",
            "table_versions",
            "history_settings",
            "deployments",
            "metrics",
            "shifu_memories",
            "web_access",
            "views",
            "ai_models",
            "ai_settings",
            "ai_usage",
            "workspaces",
            "workspace_members",
            "workspace_schemas",
            "workspace_connections",
            "item_versions",
            "table_trash",
            "dashboard_sharing",
            "dashboard_mails",
            "dashboard_mail_people",
            "shifu_ratings",
            "shifu_examples",
            "shifu_tests",
            "query_log_switches",
            "query_log",
            "sso",
        ):
            del about["database"][later]
        for table, columns in about["database"].items():
            if "workspace_id" in columns:
                at = columns.index("workspace_id")
                columns.remove("workspace_id")
                rows = parts[f"database/{table}"].decode().splitlines()
                rows = ["\t".join(v for i, v in enumerate(row.split("\t")) if i != at) for row in rows]
                parts[f"database/{table}"] = "".join(row + "\n" for row in rows).encode()
        # The last two columns, so a backup of then has nothing in their place.
        assert about["database"]["items"][-2:] == ["deleted_at", "deleted_by"]
        del about["database"]["items"][-2:]
        rows = parts["database/items"].decode().splitlines()
        parts["database/items"] = "".join(row.rsplit("\t", 2)[0] + "\n" for row in rows).encode()
        for table, new in (
            ("connections", ["write_schemas"]),
            ("job_steps", ["send", "connection_id"]),
            ("job_run_steps", ["rows_sent"]),
            ("users", ["sso_subject"]),
        ):
            assert about["database"][table][-len(new) :] == new
            del about["database"][table][-len(new) :]
            rows = parts[f"database/{table}"].decode().splitlines()
            rows = "".join(row.rsplit("\t", len(new))[0] + "\n" for row in rows)
            parts[f"database/{table}"] = rows.encode()
        about["database"]["jobs"].remove("from_git")
        about["database"]["job_runs"].remove("git_commit")
        columns = about["database"]["shifu_settings"]
        columns.remove("claude_key")
        about["database"]["shifu_settings"] = ["api_key", "model"]
        parts["database/shifu_settings"] = b"sk-old-key\tclaude-opus-5-6\n"

    assert put_back(admin, changed(name, change))["error"] is None
    sign_in(admin, "ada")
    assert admin.get("/api/shifu/settings").json()["key_ends_with"] == "-key"
    me = admin.get("/api/me").json()
    assert (me["role"], [one["name"] for one in me["workspaces"]]) == ("admin", ["Main"])
    with app.state.pool.connection() as db:
        assert db.execute("SELECT api_key FROM shifu_settings").fetchone()["api_key"] is None


def test_closed_during_a_restore(admin, person):
    viewer = person("ann", "viewer")
    app.state.backups.closed_for_restore = True
    try:
        reply = viewer.get("/api/schemas")
        assert reply.status_code == 503 and "putting back a backup" in reply.json()["detail"]
        assert viewer.get("/api/backups/progress").json() == {"restoring": True}
        assert viewer.get("/healthz").status_code == 200
    finally:
        app.state.backups.closed_for_restore = False


def test_only_for_admins(admin, person, browser):
    name = back_up(admin)
    editor = person("ed", "editor")
    for client, status in ((editor, 403), (browser(), 401)):
        assert client.get("/api/backups").status_code == status
        assert client.post("/api/backups").status_code == status
        assert client.post("/api/backups/upload", content=b"x").status_code == status
        assert client.get(f"/api/backups/files/{name}").status_code == status
        assert client.delete(f"/api/backups/files/{name}").status_code == status
        assert client.post(f"/api/backups/files/{name}/restore", json={}).status_code == status
    for odd in ("..%2F..%2Fvault_key", "lakedojo.zip", "%2Fetc%2Fpasswd"):
        assert admin.get(f"/api/backups/files/{odd}").status_code == 404


def test_every_night(admin, monkeypatch):
    backups = app.state.backups
    # LakeDojo's own clock must not make one in the same second.
    start = backups.start
    monkeypatch.setattr(backups, "start", lambda kind="manual": None if kind == "daily" else start(kind))
    settings = {"daily": True, "keep": 2, "zone": "Europe/Paris"}
    assert not backups._is_due(datetime.now(UTC))
    admin.put("/api/backups/settings", json=settings).raise_for_status()
    assert backups._is_due(datetime.now(UTC))
    for day in (1, 2, 3):
        (backups.folder / f"lakedojo-2026010{day}-020000-daily.zip").write_bytes(b"")
    # Three in the morning in Paris is two o'clock in UTC, in winter.
    assert not backups._is_due(datetime(2026, 1, 4, 1, 59, tzinfo=UTC))
    assert backups._is_due(datetime(2026, 1, 4, 2, 1, tzinfo=UTC))
    keep = back_up(admin)
    backups.make("daily")
    names = sorted(path.name for path in backups.folder.iterdir())
    assert keep in names and len([n for n in names if "daily" in n]) == 2
    assert "lakedojo-20260103-020000-daily.zip" in names
    backups._begin("backup")
    backups._end("No space.")
    backups._warn_admins("No space.")
    assert "daily backup failed" in admin.get("/api/notices").text
    assert not backups._is_due(datetime.now(UTC))


def test_nothing_is_forgotten():
    """A new table or a new encrypted column has to be thought of here."""
    with psycopg.connect(**connect_options() | {"row_factory": psycopg.rows.tuple_row}) as con:
        found = backup_file._own_tables(con)
        locked = {
            f"{table}.{column}"
            for table, column in con.execute(
                """SELECT table_name, column_name FROM information_schema.columns
                   WHERE table_schema = 'public' AND data_type = 'bytea'"""
            )
        }
    assert found.keys() >= backup_file.LEFT_OUT
    known = {f"{table}.{column}" for table, columns in backup_file.LOCKED.items() for column in columns}
    # These are hashes, and the content of a file.
    assert locked - known == {"sessions.token_hash", "api_tokens.token_hash", "chat_files.content"}
