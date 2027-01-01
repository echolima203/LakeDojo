"""What must hold for the whole app, also for addresses that are added later."""

import re

import pytest
from fastapi.routing import APIRoute
from urllib3 import HTTPResponse

from lakedojo.git_remote import GitError, GitRemote
from lakedojo.lake import LakeError
from lakedojo.main import FILES, app
from lakedojo.statement import understand

FOR_ANYONE = {
    ("GET", "/api/status"),
    ("POST", "/api/setup"),
    ("POST", "/api/login"),
    ("POST", "/api/logout"),
    ("GET", "/api/backups/progress"),
    # What the sign-in page shows, and the way to the identity provider and back.
    ("GET", "/api/sso/sign-in"),
    ("GET", "/api/sso/start"),
    ("GET", "/api/sso/callback"),
}
ONLY_ADMINS = re.compile(
    r"/api/(users|costs|backups(?!/progress)|packages/settings|shifu/settings|table-history/settings"
    r"|notifications/(settings|mail|channels)|sso(?!/(sign-in|start|callback)))"
)


def routes():
    found = []

    def look(router, prefix=""):
        for route in router.routes:
            if isinstance(route, APIRoute):
                found.extend((method, prefix + route.path) for method in route.methods)
            elif hasattr(route, "original_router"):
                look(route.original_router, prefix)

    look(app)
    return sorted(one for one in set(found) if one[1].startswith("/api"))


def fill(path):
    values = {
        "file_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12,
        "run_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12,
    }
    return re.sub(r"{(\w+)}", lambda m: values.get(m[1], "1"), path)


def test_nothing_without_signing_in(admin, browser):
    assert len(routes()) > 100
    stranger = browser()
    for method, path in routes():
        if (method, path) in FOR_ANYONE:
            continue
        reply = stranger.request(method, fill(path))
        # 422 is about the address or the text itself, and is said before anything else happens.
        assert reply.status_code in (401, 422), (method, path, reply.status_code)
        if reply.status_code == 422:
            assert "body" in reply.text or "query" in reply.text or "path" in reply.text, (method, path)


def test_settings_are_for_admins(person):
    for role in ("viewer", "editor"):
        client = person(role, role)
        checked = 0
        for method, path in routes():
            if ONLY_ADMINS.match(path):
                reply = client.request(method, fill(path), json={})
                assert reply.status_code in (403, 422), (method, path, reply.status_code)
                checked += reply.status_code == 403
        assert checked > 5


def test_a_huge_request(browser):
    reply = browser().post("/api/login", content=b" " * (31 * 2**20))
    assert reply.status_code == 413
    # Also when it doesn't say how long it is.
    reply = browser().post("/api/login", content=(b" " * 2**20 for _ in range(31)))
    assert reply.status_code in (400, 413)


def test_files_have_their_own_limit():
    takes_files = {
        "/api/uploads",
        "/api/shifu/files",
        "/api/backups/upload",
        "/api/schemas/{name}/files",
    }
    assert {path for method, path in routes() if method == "POST" and FILES.fullmatch(path)} == takes_files


def test_other_sites_cant_change_anything(admin):
    reply = admin.post("/api/schemas", json={"name": "x"}, headers={"Origin": "https://evil.example"})
    assert reply.status_code == 403


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT __internal_decompress_string(1::HUGEINT)",
        "SELECT * FROM iceberg_metadata('lake.shop.orders')",
        "SELECT * FROM iceberg_expire_snapshots('lake.shop.orders')",
        "FROM 's3://lake/shop/orders/data/x.parquet'",
        "CALL iceberg_expire_snapshots('lake.shop.orders')",
        "SELECT * FROM shop.orders AT (VERSION => (SELECT getenv('HOME')))",
    ],
)
def test_no_way_around(sql):
    with pytest.raises(LakeError):
        understand(sql)


def test_git_stays_on_https(monkeypatch):
    """A repository on the internet can't send LakeDojo to a service inside, with a redirect."""
    remote = GitRemote("https://git.example/a/b.git", None)
    asked = []

    def answer(pool, method, url, **more):
        asked.append(url)
        place = {"Location": "http://storage:8888/files/"}
        return HTTPResponse(b"", status=302, headers=place, preload_content=False)

    monkeypatch.setattr("urllib3.connectionpool.HTTPConnectionPool.urlopen", answer)
    with pytest.raises(GitError, match="without https"):
        remote.fetch(None)
    assert len(asked) == 1
