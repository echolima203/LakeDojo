import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import urlsplit

import nbformat
import pytest

from lakedojo import git_host, notebook_file
from lakedojo.git_remote import INSIDE
from lakedojo.main import app

from .git_server import TOKEN, GitServer
from .test_jobs import job, run

JUPYTER = {
    "cells": [
        {"cell_type": "markdown", "metadata": {}, "source": ["# Sales\n", "by city"]},
        {
            "cell_type": "code", "execution_count": 3, "metadata": {"tags": ["x"]}, "source": "print(1)",
            "outputs": [{"output_type": "stream", "name": "stdout", "text": "secret value"}],
        },
        {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
         "source": "%sql\nSELECT 1"},
    ],
    "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
    "nbformat": 4,
    "nbformat_minor": 2,
}  # fmt: skip


@pytest.fixture
def git(tmp_path):
    server = GitServer(tmp_path)
    yield server
    server.close()


@pytest.fixture
def repo(git):
    return git.make(
        "reports",
        {
            "README.md": "# Reports\n",
            "top.sql": "SELECT 1\n",
            "daily/city sales.sql": "SELECT 'é'",
            "daily/deep/report.ipynb": json.dumps(JUPYTER),
            "broken.ipynb": "{not json",
            "binary.sql": b"\xff\xfe\x00",
        },
    )


def add(client, git, name="reports", **extra):
    body = {"url": f"{git.address}/{name}.git", "token": TOKEN, **extra}
    return client.post("/api/git", json=body)


@pytest.fixture
def folder(admin, git, repo):
    reply = add(admin, git)
    assert reply.status_code == 201, reply.text
    assert reply.json()["skipped"] == 3
    return f"/api/git/{reply.json()['folder_id']}"


def items(client):
    return {item["name"]: item for item in client.get("/api/items").json()}


def text(client, name):
    return client.get(f"/api/items/{items(client)[name]['id']}").json()["content"]


def write(client, item_name, content=None, **change):
    item = items(client)[item_name]
    body = {"version": item["version"], "content": content, **change}
    client.patch(f"/api/items/{item['id']}", json=body).raise_for_status()


def changed(client, folder):
    return {c["path"]: c["change"] for c in client.get(folder).json()["changes"]}


def test_notebook_files():
    cells = [
        {"id": "a", "type": "sql", "source": "SELECT 1\n", "name": "df"},
        {"id": "b", "type": "rust", "source": "let x = 1;\nx", "name": ""},
        {"id": "c", "type": "python", "source": "", "name": ""},
        {"id": "d", "type": "text", "source": "é\n\n", "name": ""},
        {"id": "e", "type": "sql", "source": "", "name": ""},
    ]
    file = notebook_file.to_file(json.dumps({"cells": cells}))
    nbformat.validate(nbformat.reads(file, as_version=4))
    assert json.loads(notebook_file.from_file(file)) == {"cells": cells}
    for wrong in ("[]", "{}", '{"cells": [1]}', '{"cells": 1}', '{"cells": [{"cell_type": "code"}]}', "["):
        assert notebook_file.from_file(wrong) is None


def test_files_become_items(admin, folder):
    assert set(items(admin)) == {"top", "city sales", "report"}
    assert text(admin, "city sales") == "SELECT 'é'"
    cells = json.loads(text(admin, "report"))["cells"]
    assert [(cell["type"], cell["source"]) for cell in cells] == [
        ("text", "# Sales\nby city"), ("python", "print(1)"), ("sql", "SELECT 1"),
    ]  # fmt: skip
    folders = {f["id"]: f for f in admin.get("/api/folders").json()}
    deep = folders[items(admin)["report"]["folder_id"]]
    assert deep["name"] == "deep" and folders[deep["parent_id"]]["name"] == "daily"
    assert changed(admin, folder) == {}
    shown = admin.get(folder)
    assert shown.json()["branch"] == "main" and shown.json()["has_token"] and TOKEN not in shown.text


def test_commit_and_push(admin, folder, repo):
    write(admin, "top", "SELECT 2")
    write(admin, "city sales", name="towns/all")
    parent = int(folder.rsplit("/", 1)[1])
    admin.post("/api/items", json={"kind": "query", "name": "new", "content": "", "folder_id": parent})
    expected = {
        "daily/city sales.sql": "deleted",
        "daily/towns-all.sql": "added",
        "new.sql": "added",
        "top.sql": "changed",
    }
    assert changed(admin, folder) == expected
    paths = [path for path in expected if path != "new.sql"]
    reply = admin.post(f"{folder}/commit", json={"message": "Bigger é", "paths": paths})
    assert reply.status_code == 200, reply.text
    assert changed(admin, folder) == {"new.sql": "added"}
    files = repo.pull()
    assert files["top.sql"] == "SELECT 2\n" and files["daily/towns-all.sql"] == "SELECT 'é'\n"
    assert "daily/city sales.sql" not in files and "new.sql" not in files
    # What LakeDojo doesn't use is still there, and an untouched notebook was not rewritten.
    assert files["README.md"] == "# Reports\n" and files["broken.ipynb"] == "{not json"
    assert json.loads(files["daily/deep/report.ipynb"]) == JUPYTER
    log = repo.git("log", "-1", "--format=%an|%ae|%s|%P")
    assert log.startswith("Ada|ada@example.com|Bigger é|") and log.strip()[-1] != "|"
    assert repo.git("fsck", "--strict") is not None
    assert admin.post(f"{folder}/commit", json={"message": "x", "paths": ["top.sql"]}).status_code == 409


def test_new_branch(admin, folder, repo):
    write(admin, "top", "SELECT 3")
    body = {"message": "Try", "paths": ["top.sql"], "new_branch": "ada/try"}
    assert admin.post(f"{folder}/commit", json=body).json()["branch"] == "ada/try"
    assert repo.pull("ada/try")["top.sql"] == "SELECT 3\n" and repo.pull("main")["top.sql"] == "SELECT 1\n"
    write(admin, "top", "SELECT 4")
    assert admin.post(f"{folder}/commit", json=body | {"new_branch": "main"}).status_code == 409
    admin.post(f"{folder}/commit", json=body | {"new_branch": ""}).raise_for_status()
    assert repo.pull("ada/try")["top.sql"] == "SELECT 4\n"
    for wrong in ("a b", "a..b", "-/", "x.lock", "a:b"):
        assert admin.post(f"{folder}/commit", json=body | {"new_branch": wrong}).status_code == 422


def test_pull(admin, folder, repo):
    repo.push({"top.sql": "SELECT 10\n", "daily/deep/report.ipynb": None, "more/x.sql": "SELECT 5"})
    write(admin, "city sales", "SELECT 'mine'")
    reply = admin.post(f"{folder}/commit", json={"message": "x", "paths": ["daily/city sales.sql"]})
    assert reply.status_code == 409 and "Pull" in reply.text
    assert admin.post(f"{folder}/pull", json={}).json() == {"conflicts": [], "changed": 3, "skipped": 3}
    assert text(admin, "top") == "SELECT 10\n" and text(admin, "x") == "SELECT 5"
    assert text(admin, "city sales") == "SELECT 'mine'" and "report" not in items(admin)
    assert "deep" not in [f["name"] for f in admin.get("/api/folders").json()]
    assert changed(admin, folder) == {"daily/city sales.sql": "changed"}
    assert admin.post(f"{folder}/pull", json={}).json()["changed"] == 0


def test_changed_on_both_sides(admin, folder, repo):
    parent = int(folder.rsplit("/", 1)[1])
    write(admin, "top", "SELECT 'mine'")
    write(admin, "city sales", "SELECT 'mine'")
    admin.delete(f"/api/items/{items(admin)['report']['id']}").raise_for_status()
    for name in ("same", "other"):
        item = {"kind": "query", "name": name, "content": "SELECT 'mine'", "folder_id": parent}
        admin.post("/api/items", json=item).raise_for_status()
    other = JUPYTER | {"cells": JUPYTER["cells"][:1]}
    repo.push(
        {
            "top.sql": "SELECT 'theirs'",
            "daily/city sales.sql": None,
            "daily/deep/report.ipynb": json.dumps(other),
            "same.sql": "SELECT 'mine'\n",
            "other.sql": "SELECT 'theirs'",
        }
    )
    both = ["daily/city sales.sql", "daily/deep/report.ipynb", "other.sql", "top.sql"]
    asked = admin.post(f"{folder}/pull", json={"keep": {"top.sql": "mine"}}).json()
    assert asked["conflicts"] == both and text(admin, "top") == "SELECT 'mine'"
    mine = dict.fromkeys(both, "mine") | {"other.sql": "theirs"}
    assert admin.post(f"{folder}/pull", json={"keep": mine}).json()["conflicts"] == []
    assert text(admin, "other") == "SELECT 'theirs'"
    left = {
        "daily/city sales.sql": "added",
        "daily/deep/report.ipynb": "deleted",
        "top.sql": "changed",
    }
    assert changed(admin, folder) == left
    admin.post(f"{folder}/commit", json={"message": "Mine", "paths": list(left)}).raise_for_status()
    files = repo.pull()
    assert files["top.sql"] == files["daily/city sales.sql"] == files["same.sql"] == "SELECT 'mine'\n"
    assert "daily/deep/report.ipynb" not in files and changed(admin, folder) == {}

    repo.push({"top.sql": "SELECT 'again'", "daily/city sales.sql": None})
    write(admin, "top", "SELECT 7")
    write(admin, "city sales", "SELECT 7")
    theirs = {"top.sql": "theirs", "daily/city sales.sql": "theirs"}
    admin.post(f"{folder}/pull", json={"keep": theirs}).raise_for_status()
    assert text(admin, "top") == "SELECT 'again'" and "city sales" not in items(admin)
    assert changed(admin, folder) == {}


def test_empty_repository(admin, git):
    empty = git.make("empty", {})
    folder = f"/api/git/{add(admin, git, 'empty').json()['folder_id']}"
    parent = int(folder.rsplit("/", 1)[1])
    item = {"kind": "notebook", "name": "first", "content": '{"cells": []}', "folder_id": parent}
    admin.post("/api/items", json=item).raise_for_status()
    admin.post(f"{folder}/commit", json={"message": "First", "paths": ["first.ipynb"]}).raise_for_status()
    assert list(empty.pull()) == ["first.ipynb"]
    assert admin.post(f"{folder}/pull", json={}).json()["changed"] == 0


def test_dashboards_go_along(admin, folder, repo):
    parent = int(folder.rsplit("/", 1)[1])
    widget = {"id": "a", "type": "counter", "title": "É", "sql": "SELECT 1"}
    item = {
        "kind": "dashboard",
        "name": "Sales",
        "folder_id": parent,
        "content": json.dumps({"widgets": [widget]}),
    }
    admin.post("/api/items", json=item).raise_for_status()
    path = "Sales.dashboard.json"
    assert changed(admin, folder) == {path: "added"}
    admin.post(f"{folder}/commit", json={"message": "Add", "paths": [path]}).raise_for_status()
    file = repo.pull()[path]
    assert json.loads(file)["widgets"][0]["title"] == "É" and changed(admin, folder) == {}
    repo.push({path: file.replace("SELECT 1", "SELECT 2"), "wrong.dashboard.json": '{"widgets": 1}'})
    admin.post(f"{folder}/pull", json={}).raise_for_status()
    assert "SELECT 2" in text(admin, "Sales") and "wrong" not in items(admin)
    assert changed(admin, folder) == {}


def test_two_files_with_the_same_name(admin, folder):
    parent = int(folder.rsplit("/", 1)[1])
    item = {"kind": "query", "name": "top", "content": "", "folder_id": parent}
    admin.post("/api/items", json=item).raise_for_status()
    reply = admin.get(folder)
    assert reply.status_code == 409 and "Rename one" in reply.text


def test_what_is_refused(admin, git, repo, person):
    assert "refused this one" in add(admin, git, token="wrong").json()["detail"]
    assert "wants a token" in add(admin, git, token="").json()["detail"]
    assert add(admin, git, "nothing").status_code == 422
    assert "no branch called" in add(admin, git, branch="nothing").json()["detail"]
    for url in (
        "file:///etc",
        "ssh://git@x/y",
        "https://user:pass@example.com/x",
        "https://example.com",
        "x",
    ):
        assert admin.post("/api/git", json={"url": url}).status_code == 422, url
    assert admin.get("/api/folders").json() == []
    assert add(person("vic", "viewer"), git).status_code == 403


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:{port}/shop.git",
        "http://localhost:{port}/shop.git",
        "http://[::1]:{port}/shop.git",
        "http://169.254.169.254/latest/x.git",
        "http://10.0.0.7/x.git",
        "http://0x7f.1:{port}/shop.git",
    ],
)
def test_only_repositories_on_the_internet(admin, git, monkeypatch, url):
    """Otherwise a Git folder would be a way to ask the other services in here."""
    monkeypatch.delenv("LAKEDOJO_GIT_ALLOW_INSIDE")
    port = urlsplit(git.address).port
    reply = admin.post("/api/git", json={"url": url.format(port=port)})
    assert reply.status_code == 422, reply.text
    assert reply.json()["detail"] in (INSIDE, "There is no server at this address.")
    assert admin.get("/api/folders").json() == []


def test_private_and_disconnect(admin, git, folder, person):
    ed = person("ed", "editor")
    assert ed.get("/api/git").json() == []
    for method, path in (("GET", ""), ("DELETE", ""), ("POST", "/pull")):
        assert ed.request(method, folder + path, json={}).status_code == 404
    parent = int(folder.rsplit("/", 1)[1])
    assert "inside another" in add(admin, git, parent_id=parent).json()["detail"]
    assert add(admin, git).status_code == 409
    with app.state.pool.connection() as db:
        assert TOKEN.encode() not in bytes(db.execute("SELECT token FROM git_folders").fetchone()["token"])
    admin.put(f"{folder}/token", json={"token": "wrong"}).raise_for_status()
    assert admin.post(f"{folder}/pull", json={}).status_code == 422
    assert admin.delete(folder).status_code == 204
    assert admin.get("/api/git").json() == [] and "top" in items(admin)


class FakeGitHub(BaseHTTPRequestHandler):
    """Answers like GitHub, for one repository with the main branch "main"."""

    seen: ClassVar[list] = []
    pulls: ClassVar[list] = []

    def do_GET(self):
        self.answer()

    do_POST = do_GET

    def answer(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        self.seen.append((self.command, self.path, self.headers["Authorization"], body))
        path, status = self.path.partition("?")[0], 200
        if self.headers["Authorization"] != f"Bearer {TOKEN}":
            status, reply = 401, {"message": "Bad credentials"}
        elif path == "/repos/shop/reports":
            reply = {"default_branch": "main"}
        elif path == "/repos/shop/reports/pulls" and self.command == "GET":
            reply = self.pulls[-1:]
        elif path == "/repos/shop/reports/pulls" and body["title"] == "Nothing":
            status = 422
            reply = {"message": "Validation Failed", "errors": [{"message": "No commits between main and x"}]}
        elif path == "/repos/shop/reports/pulls":
            status, number = 201, len(self.pulls) + 1
            url = f"https://github.com/shop/reports/pull/{number}"
            reply = {"number": number, "title": body["title"], "html_url": url, "state": "open"}
            self.pulls.append(reply)
        else:
            status, reply = 404, {"message": "Not Found"}
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@pytest.fixture
def github(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(git_host, "GITHUB", f"http://127.0.0.1:{server.server_port}")
    FakeGitHub.seen.clear()
    FakeGitHub.pulls.clear()
    yield FakeGitHub
    server.shutdown()
    server.server_close()


def at_github(folder, url="https://github.com/shop/reports.git", **change):
    with app.state.pool.connection() as db:
        db.execute("UPDATE git_folders SET url = %s WHERE folder_id = %s", [url, folder.rsplit("/", 1)[-1]])
        for name, value in change.items():
            db.execute(f"UPDATE git_folders SET {name} = %s WHERE url = %s", [value, url])


def test_pull_requests(admin, folder, github):
    at_github(folder)
    about = admin.get(f"{folder}/pull-request").json()
    assert about == {"main": "main", "newest": None, "can_open": False, "page": None}
    at_github(folder, branch="new-cities")
    assert admin.get(f"{folder}/pull-request").json()["can_open"]
    assert "head=shop%3Anew-cities" in github.seen[-1][1]

    made = admin.post(f"{folder}/pull-request", json={"title": " Cities ", "text": "Please look"})
    assert made.status_code == 201, made.text
    assert made.json() == {
        "number": 1, "title": "Cities", "url": "https://github.com/shop/reports/pull/1", "state": "open",
    }  # fmt: skip
    sent = {"title": "Cities", "body": "Please look", "head": "new-cities", "base": "main"}
    assert github.seen[-1] == ("POST", "/repos/shop/reports/pulls", f"Bearer {TOKEN}", sent)
    assert admin.get(f"{folder}/pull-request").json()["newest"]["number"] == 1

    github.pulls[-1] |= {"state": "closed", "merged_at": "2026-01-01T00:00:00Z"}
    assert admin.get(f"{folder}/pull-request").json()["newest"]["state"] == "merged"
    refused = admin.post(f"{folder}/pull-request", json={"title": "Nothing"})
    assert refused.status_code == 422
    assert "No commits between main and x" in refused.json()["detail"]
    at_github(folder, url="https://github.com/shop/secret")
    assert "Pull requests: read and write" in admin.get(f"{folder}/pull-request").json()["detail"]


def test_pull_requests_without_github(admin, folder, github):
    at_github(folder, url="https://gitlab.com/shop/reports.git", branch="a&b")
    about = admin.get(f"{folder}/pull-request").json()
    assert not about["can_open"]
    assert about["page"].startswith("https://gitlab.com/shop/reports/-/merge_requests/new?")
    assert about["page"].endswith("=a%26b")
    assert admin.post(f"{folder}/pull-request", json={"title": "x"}).status_code == 422
    at_github(folder, url="https://github.com/shop/reports.git", token=None)
    assert admin.get(f"{folder}/pull-request").json()["page"] == (
        "https://github.com/shop/reports/pull/new/a%26b"
    )
    assert github.seen == []


def test_change_branch(admin, folder, repo):
    repo.git("checkout", "-b", "next")
    repo.push({"top.sql": "SELECT 2\n", "only next.sql": "SELECT 3"})
    assert admin.get(f"{folder}/branches").json() == ["main", "next"]
    write(admin, "city sales", "SELECT 'mine'")

    assert admin.post(f"{folder}/pull", json={"branch": "next"}).json()["conflicts"] == []
    assert admin.get(folder).json()["branch"] == "next"
    assert text(admin, "top") == "SELECT 2\n"
    assert changed(admin, folder) == {"daily/city sales.sql": "changed"}

    write(admin, "top", "SELECT 'mine too'")
    asked = admin.post(f"{folder}/pull", json={"branch": "main"}).json()
    assert asked["conflicts"] == ["top.sql"]
    assert admin.get(folder).json()["branch"] == "next"
    admin.post(f"{folder}/pull", json={"branch": "main", "keep": {"top.sql": "theirs"}}).raise_for_status()
    assert admin.get(folder).json()["branch"] == "main"
    assert text(admin, "top") == "SELECT 1\n"
    assert "only next" not in items(admin)
    assert admin.post(f"{folder}/pull", json={"branch": "gone"}).status_code == 422


def test_jobs_run_from_git(admin, folder, repo):
    top = items(admin)["top"]["id"]
    made = job(admin, top, items(admin)["report"]["id"], from_git=True)
    repo.push({"top.sql": "SELECT 'from Git'\n"})
    write(admin, "top", "SELECT 'not committed'")
    done = run(admin, made)
    assert done["steps"][0]["cells"][0]["outputs"][0]["rows"] == [["from Git"]]
    head = repo.git("rev-parse", "--short=7", "HEAD").strip()
    assert done["git_commit"] == f"main {head}"
    assert text(admin, "top") == "SELECT 'not committed'"  # the files here stay as they are

    repo.push({"top.sql": None})
    done = run(admin, made)
    assert done["status"] == "failed"
    assert "top.sql is no longer in the branch main" in done["steps"][0]["error"]

    plain = admin.post("/api/items", json={"kind": "query", "name": "plain", "content": "SELECT 1"}).json()
    body = {"name": "Plain", "steps": [plain["id"]], "schedule": None, "zone": "UTC", "from_git": True}
    refused = admin.post("/api/jobs", json=body)
    assert refused.status_code == 422
    assert "plain is not in one of your Git folders" in refused.json()["detail"]


def test_only_own_git_folders(folder, person):
    other = person("Bob", "editor")
    for way in ("branches", "pull-request"):
        assert other.get(f"{folder}/{way}").status_code == 404
    assert other.post(f"{folder}/pull-request", json={"title": "x"}).status_code == 404
