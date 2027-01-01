"""The tests use a real Postgres and real storage: docker compose -f tests/services.yml up -d --wait"""

import contextlib
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from lakedojo import sso
from lakedojo.main import app
from lakedojo.security import LoginThrottle

from .fake_claude import FakeClaude
from .helpers import account, sign_in

# Short, because the names of Unix sockets can't be long.
folder = Path(tempfile.mkdtemp(prefix="ld-", dir="/tmp"))
folder.chmod(0o711)
secret = folder / "storage_key"
secret.write_text("test-only-secret")
vault_key = folder / "vault_key"
vault_key.write_text("test-only-key " * 3)
(folder / "backups").mkdir()
os.environ |= {
    "LAKEDOJO_DB_HOST": "localhost",
    "LAKEDOJO_DB_PORT": "55432",
    "LAKEDOJO_DB_NAME": "lakedojo_test",
    "LAKEDOJO_S3_HOST": "localhost:58333",
    "LAKEDOJO_CATALOG_URL": "http://localhost:58181",
    "LAKEDOJO_S3_SECRET_FILE": str(secret),
    "LAKEDOJO_VAULT_KEY_FILE": str(vault_key),
    "LAKEDOJO_NOTEBOOK_SOCKET": str(folder / "n.sock"),
    "LAKEDOJO_NOTEBOOK_WORK": str(folder / "work"),
    "LAKEDOJO_NOTEBOOK_PACKAGES": str(folder / "packages"),
    "LAKEDOJO_NOTEBOOK_DISK_MB": "40",
    "LAKEDOJO_APP_DISK_MB": "40",
    "LAKEDOJO_DISK_CHECK_SECONDS": "0.5",
    "LAKEDOJO_PACKAGE_DOWNLOADS": str(folder / "downloads"),
    "LAKEDOJO_BACKUP_FOLDER": str(folder / "backups"),
    "LAKEDOJO_GIT_ALLOW_HTTP": "true",
    "LAKEDOJO_GIT_ALLOW_INSIDE": "true",
    "LAKEDOJO_SSO_ALLOW_HTTP": "true",
    "LAKEDOJO_JOBS_CHECK_SECONDS": "0.2",
    "LAKEDOJO_APPS": str(folder / "a"),
    "LAKEDOJO_APPS_HOME": str(folder / "apps"),
    "LAKEDOJO_APPS_WORK": str(folder / "apps-work"),
    "LAKEDOJO_RUST": str(folder / "no-rust"),
}
NOTEBOOKS = Path(__file__).parents[2] / "notebooks" / "server.py"


(folder / "a" / "tables").mkdir(parents=True)  # The other service makes it, but starts later here.


@pytest.fixture(scope="session")
def server():
    with TestClient(app) as client:
        assert app.state.pool.kwargs["dbname"].endswith("_test"), "refusing to empty a real database"
        yield client


def wait_for_socket(path: Path) -> None:
    """The file is there a moment before the service listens."""
    for _ in range(100):
        with socket.socket(socket.AF_UNIX) as door, contextlib.suppress(OSError):
            door.connect(str(path))
            return
        time.sleep(0.1)


@pytest.fixture(scope="session")
def python():
    """The notebook service, as a normal process instead of a container."""
    process = subprocess.Popen(
        [sys.executable, str(NOTEBOOKS)], env={**os.environ, "LAKEDOJO_SERVER_UID": "-1"}
    )
    wait_for_socket(folder / "n.sock")
    yield process
    process.terminate()
    process.wait(20)


@pytest.fixture(scope="session")
def app_service():
    """The service that runs apps, as a normal process instead of a container."""
    process = subprocess.Popen(
        [sys.executable, str(NOTEBOOKS.with_name("apps.py"))],
        env={**os.environ, "LAKEDOJO_SERVER_UID": "-1"},
    )
    wait_for_socket(folder / "a" / "apps.sock")
    yield process
    process.terminate()
    process.wait(20)


def empty(tries: int = 5) -> None:
    """What works in the background uses the same tables in another order, so the two can block each other."""
    try:
        with app.state.pool.connection() as con:
            con.execute("LOCK TABLE jobs, users, job_runs")
            con.execute(
                "TRUNCATE users, ai_models, views, schemas, shifu_settings, mail_settings, own_address, "
                "channels, table_trash CASCADE"
            )
            con.execute("DELETE FROM workspaces WHERE id <> (SELECT min(id) FROM workspaces)")
            con.execute("UPDATE workspaces SET name = 'Main', description = '', catalog_open = true")
            con.execute("UPDATE backup_settings SET daily = false, keep = DEFAULT, password = NULL")
            con.execute("UPDATE history_settings SET keep_days = NULL, tidied_at = now()")
            con.execute("UPDATE package_settings SET allow = DEFAULT, listed = DEFAULT")
            con.execute("UPDATE ai_settings SET ask_above = DEFAULT, at_most = DEFAULT")
            con.execute(
                "UPDATE web_access SET allow = DEFAULT, listed = DEFAULT, "
                "apps_allow = DEFAULT, apps_listed = DEFAULT"
            )
            con.execute("DELETE FROM sso")
            con.execute("INSERT INTO sso DEFAULT VALUES")
    except psycopg.errors.DeadlockDetected:
        if tries == 1:
            raise
        empty(tries - 1)


@pytest.fixture
def browser(server):
    """Makes separate browsers, each with its own cookies, on an empty installation."""
    lake = app.state.lake
    with app.state.pool.connection() as con:
        for schema in con.execute("SELECT name FROM schemas").fetchall():
            for table in lake.tables(schema["name"], trash=True):
                lake.drop_table(schema["name"], table)
            lake.drop_schema(schema["name"])
    empty()
    app.state.throttle = LoginThrottle()
    app.state.sso_flows = sso.Flows()
    return lambda: TestClient(app)


@pytest.fixture
def admin(browser):
    client = browser()
    assert client.post("/api/setup", json=account("ada")).status_code == 201
    return client


@pytest.fixture
def person(admin, browser):
    """Adds someone with a role and returns their signed-in browser."""

    def add(name, role):
        admin.post("/api/users", json=account(name, role=role)).raise_for_status()
        client = browser()
        client.user_id = sign_in(client, name).json()["id"]
        return client

    return add


@pytest.fixture
def claude(monkeypatch):
    """Stands in for the Claude API. Tests say what it answers and see what it was sent."""
    fake = FakeClaude()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.address)
    yield fake
    fake.close()
