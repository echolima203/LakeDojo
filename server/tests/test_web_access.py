import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lakedojo import web_access
from lakedojo.app_content import from_git, in_git
from lakedojo.main import app
from lakedojo.shifu import NewQuestion
from lakedojo.shifu_apps import find_problem

from . import test_jobs
from .test_apps import deploy, files, new_app, opened
from .test_notebooks import notebook, run

CALL = "import requests\nprint(requests.get('http://{}/hello?a=1', timeout=20).text)"
TUNNEL = """import http.client, os, urllib.parse, base64
proxy = urllib.parse.urlsplit(os.environ["https_proxy"])
key = base64.b64encode(f"{proxy.username}:{proxy.password}".encode()).decode()
there = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=20)
there.set_tunnel("api.example.com", PORT, {"Proxy-Authorization": "Basic " + key})
there.request("POST", "/tunnel", b"x" * 300_000)
print(there.getresponse().read().decode())"""


@pytest.fixture
def site(monkeypatch):
    """Stands in for every site on the internet. Its name decides what the check says."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            size = int(self.headers.get("Content-Length") or 0)
            asked.append((self.path, dict(self.headers), len(self.rfile.read(size))))
            if self.path == "/slow":
                time.sleep(30)
            data = f"{self.path} for {self.headers['Host']}".encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port, real = server.server_port, socket.getaddrinfo

    def look_up(name, wanted, *args, **more):
        return real("127.0.0.1" if str(name).endswith("example.com") else name, wanted, *args, **more)

    monkeypatch.setattr(web_access.socket, "getaddrinfo", look_up)
    monkeypatch.setattr(web_access, "is_public", lambda address: address == "127.0.0.1")
    yield port, asked
    server.shutdown()


def allow(admin, how, *sites):
    reply = admin.put("/api/web-access/settings", json={"allow": how, "listed": sites})
    assert reply.status_code == 200, reply.text
    return reply.json()


def said(ran):
    _, events = ran
    return "".join(event.get("text", "") for event in events)


@pytest.mark.usefixtures("python")
def test_blocked_until_an_admin_allows_it(admin, person, site):
    port, asked = site
    ed = person("ed", "editor")
    theirs, call = notebook(ed), CALL.format(f"api.example.com:{port}")
    _, events = ran = run(ed, theirs, call)
    assert "LakeDojo blocked api.example.com" in said(ran)
    assert {"type": "blocked", "sites": ["api.example.com"]} in events and not asked
    # It stays on the page, and is not said again by the next cell.
    kept = ed.get(f"/api/notebooks/{theirs}/results").json()["cells"]
    assert any(one["type"] == "blocked" for cell in kept.values() for one in cell["outputs"])
    assert not any(event["type"] == "blocked" for event in run(ed, theirs, "print(1)")[1])

    assert ed.post("/api/web-access/sites", json={"site": "api.example.com"}).status_code == 403
    assert ed.get("/api/web-access/settings").status_code == 403
    allowed = admin.post("/api/web-access/sites", json={"site": "api.example.com"}).json()
    assert allowed == {"allow": "listed", "listed": ["api.example.com"]}
    # Python doesn't have to start again.
    assert f"/hello?a=1 for api.example.com:{port}" in said(run(ed, theirs, call))
    headers = {name.lower() for name in asked[0][1]}
    assert not headers & {"proxy-authorization", "proxy-connection"}


@pytest.mark.usefixtures("python")
def test_https_goes_through_a_tunnel(admin, site):
    port, asked = site
    tunnel = TUNNEL.replace("PORT", str(port))
    mine = notebook(admin)
    assert "403 LakeDojo blocked api.example.com" in said(run(admin, mine, tunnel))
    allow(admin, "listed", "*.example.com")
    assert "/tunnel for api.example.com" in said(run(admin, mine, tunnel))
    assert asked[0][2] == 300_000


@pytest.mark.usefixtures("python")
def test_all_and_none(admin, site):
    port, _ = site
    mine, call = notebook(admin), CALL.format(f"other.example.com:{port}")
    allow(admin, "all")
    assert "/hello?a=1" in said(run(admin, mine, call))
    allow(admin, "none", "other.example.com")
    _, events = ran = run(admin, mine, call)
    assert "turned off web addresses" in said(ran)
    assert not any(event["type"] == "blocked" for event in events)
    assert admin.post("/api/web-access/sites", json={"site": "x.example.com"}).status_code == 409


@pytest.mark.usefixtures("python")
def test_private_networks_stay_closed(admin):
    allow(admin, "all")
    mine = notebook(admin)
    # With a list, a bare number is refused without a button to allow it, and a listed one stays closed too.
    allow(admin, "listed", "api.example.com")
    _, events = ran = run(admin, mine, CALL.format("169.254.169.254"))
    assert "Only sites with a name" in said(ran)
    assert not any(event["type"] == "blocked" for event in events)
    assert web_access.is_listed("169.254.169.254", ["169.254.169.254"])
    with pytest.raises(web_access.Refused, match="not on the public internet"):
        web_access.connect("169.254.169.254", 80)
    allow(admin, "all")
    for name in ("localhost:55432", "[::1]:8080", "169.254.169.254", "10.0.0.1", "[::ffff:127.0.0.1]:8080"):
        # Python's libraries would not ask the proxy for localhost, so name it.
        code = CALL.format(name).replace("timeout", "proxies={'http': os.environ['http_proxy']}, timeout")
        ask_always = "import os\nos.environ['no_proxy'] = os.environ['NO_PROXY'] = ''\n"
        text = said(run(admin, mine, ask_always + code))
        assert "not on the public internet" in text, (name, text)


def test_what_is_public():
    closed = [
        "127.0.0.1", "10.1.2.3", "172.17.0.2", "192.168.1.1", "169.254.169.254", "100.100.100.200", "0.0.0.0",
        "224.0.0.1", "168.63.129.16", "::1", "::", "fe80::1%eth0", "fd00::1", "ff02::1", "::ffff:10.0.0.1",
        "64:ff9b::7f00:1", "2002:7f00:1::",
    ]  # fmt: skip
    assert [one for one in closed if web_access.is_public(one)] == []
    assert all(web_access.is_public(one) for one in ("1.1.1.1", "2606:4700:4700::1111", "64:ff9b::101:101"))


def test_names_of_sites(admin):
    listed = allow(admin, "listed", " https://API.Open-Meteo.com/v1/forecast?x=1 ", "*.Example.com", "b.de")
    assert listed["listed"] == ["*.example.com", "api.open-meteo.com", "b.de"]
    for wrong in ("localhost", "database", "10.0.0.1", "169.254.169.254", "*", "*.com", "a b.com", ""):
        reply = admin.post("/api/web-access/sites", json={"site": wrong})
        assert reply.status_code == 422, wrong
    assert web_access.is_listed("a.b.example.com", ["*.example.com"])
    assert not web_access.is_listed("example.com", ["*.example.com"])
    assert not web_access.is_listed("badexample.com", ["*.example.com", "example.com"])


def test_reads_what_a_proxy_is_asked():
    read = web_access.read_target
    assert read("CONNECT Api.Example.com:443 HTTP/1.1") == ("CONNECT", "api.example.com", 443, "/")
    assert read("GET http://a.com?x=1 HTTP/1.1") == ("GET", "a.com", 80, "/?x=1")
    for wrong in ("GET / HTTP/1.1", "GET ftp://a.com/ HTTP/1.1", "GET", "CONNECT a.com:x HTTP/1.1"):
        with pytest.raises(ValueError):
            read(wrong)
    with pytest.raises(web_access.Refused, match="port 25"):
        web_access.connect("a.com", 25)


@pytest.mark.usefixtures("python")
def test_in_a_job(admin, site):
    port, _ = site
    allow(admin, "listed", "api.example.com")
    source = CALL.format(f"api.example.com:{port}")
    made = test_jobs.job(admin, notebook(admin, {"type": "python", "source": source}))
    assert test_jobs.run(admin, made)["status"] == "done"
    allow(admin, "listed")
    outputs = test_jobs.run(admin, made)["steps"][0]["cells"][0]["outputs"]
    assert {"type": "blocked", "sites": ["api.example.com"]} in outputs


@pytest.mark.usefixtures("python")
def test_only_with_the_key_of_a_notebook(admin, site):
    allow(admin, "all")
    code = """import os, requests, urllib.parse
port = urllib.parse.urlsplit(os.environ["http_proxy"]).port
print(requests.get("http://api.example.com/", proxies={"http": f"http://notebook:wrong@127.0.0.1:{port}"}))"""
    assert "407" in said(run(admin, notebook(admin), code))


def test_shifu_knows(admin):
    def around():
        user = admin.get("/api/me").json()
        return app.state.answers._around(user, NewQuestion(question="Go"), [])

    assert "allowed: none yet" in around()
    allow(admin, "listed", "api.open-meteo.com")
    assert "allowed: api.open-meteo.com" in around()
    allow(admin, "none")
    assert "can't call any web address" in around()


# Apps

APP = """
import os

import requests
from fastapi import FastAPI

app = FastAPI()


@app.get("/call")
def call(url: str):
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = ""
    reply = requests.get(url, timeout=20)
    return f"{reply.status_code} {reply.text}"
"""


def allow_apps(admin, how, *sites):
    reply = admin.put("/api/web-access/settings?kind=apps", json={"allow": how, "listed": sites})
    assert reply.status_code == 200, reply.text


def online(**texts) -> str:
    return json.dumps(json.loads(files(**texts)) | {"internet": True})


def calls(client, address, url) -> str:
    return client.get(f"{address}call", params={"url": url}).text


@pytest.mark.usefixtures("app_service")
def test_apps_have_their_own_list(admin, person, site):
    port, asked = site
    url = f"http://api.example.com:{port}/hello"
    allow(admin, "all")  # says nothing about apps
    item = new_app(admin, online(app__py=APP))
    deploy(admin, item)
    address = opened(admin, item)
    assert "403 LakeDojo blocked api.example.com. An admin has to allow" in calls(admin, address, url)
    assert not asked

    def blocked():
        return admin.get(f"/api/apps/{item['id']}/log").json()["blocked"]

    assert blocked() == ["api.example.com"] == blocked()
    ed = person("ed", "editor")
    assert ed.post("/api/web-access/sites?kind=apps", json={"site": "api.example.com"}).status_code == 403
    assert ed.get("/api/web-access/settings?kind=apps").status_code == 403
    allowed = admin.post("/api/web-access/sites?kind=apps", json={"site": "api.example.com"}).json()
    assert allowed == {"allow": "listed", "listed": ["api.example.com"]}
    assert admin.get("/api/web-access/settings").json() == {"allow": "all", "listed": []}
    # The app doesn't have to start again.
    assert "200 /hello for api.example.com" in calls(admin, address, url) and blocked() == []
    assert not {name.lower() for name in asked[0][1]} & {"proxy-authorization", "proxy-connection"}
    allow_apps(admin, "none", "api.example.com")
    assert "turned off web addresses for apps" in calls(admin, address, url)
    reply = admin.post("/api/web-access/sites?kind=apps", json={"site": "x.example.com"})
    assert reply.status_code == 409


@pytest.mark.usefixtures("app_service")
def test_apps_never_reach_private_networks(admin):
    allow_apps(admin, "all")
    item = new_app(admin, online(app__py=APP))
    deploy(admin, item)
    address = opened(admin, item)
    for name in ("localhost:55432", "[::1]:8080", "169.254.169.254", "10.0.0.1", "[::ffff:127.0.0.1]:8080"):
        assert "not on the public internet" in calls(admin, address, f"http://{name}/"), name
    # The questions of ai_query come through the door of notebooks only.
    assert "There is no site called ai.lakedojo" in calls(admin, address, "http://ai.lakedojo/ask")


@pytest.mark.usefixtures("app_service")
def test_an_app_that_calls_a_blocked_site_while_it_starts(admin, site):
    port, _ = site
    start = f"import requests\nrequests.get('http://api.example.com:{port}').raise_for_status()\n"
    item = new_app(admin, online(app__py=start + APP))
    assert "403 Client Error: LakeDojo blocked api.example.com" in deploy(admin, item, good=False)["detail"]
    assert admin.get(f"/api/apps/{item['id']}/log").json()["blocked"] == ["api.example.com"]
    allow_apps(admin, "listed", "api.example.com")
    deploy(admin, item)


@pytest.mark.usefixtures("app_service")
def test_what_the_page_of_an_app_may_use(admin):
    item = new_app(admin, online(index__html="<h1>Hi</h1>"))
    deploy(admin, item)

    def policy():
        header = admin.get(opened(admin, item)).headers["content-security-policy"]
        rules = dict(rule.strip().partition(" ")[::2] for rule in header.split(";"))
        assert "allow-same-origin" not in rules["sandbox"] and rules["form-action"] == "'self'"
        return rules["default-src"].split(" blob:")[1].split()

    assert policy() == []
    allow_apps(admin, "listed", "*.example.com", "b.de")
    assert policy() == ["https://*.example.com", "wss://*.example.com", "https://b.de", "wss://b.de"]
    allow_apps(admin, "all")
    assert policy() == ["https:", "wss:"]
    allow_apps(admin, "none", "b.de")
    assert policy() == []


@pytest.mark.usefixtures("app_service")
def test_each_app_has_a_switch(admin, site):
    port, asked = site
    url = f"http://api.example.com:{port}/hello"
    allow_apps(admin, "all")
    item = new_app(admin, files(app__py=APP))
    deploy(admin, item)
    address = opened(admin, item)
    reply = admin.get(f"{address}call", params={"url": url})
    assert "403 This app has no internet access" in reply.text and not asked
    assert reply.headers["content-security-policy"].endswith("blob:")
    assert admin.get(f"/api/apps/{item['id']}").json()["web"] == "all"

    def switch(content):
        saved = admin.patch(f"/api/items/{item['id']}", json={"content": content, "version": item["version"]})
        assert saved.status_code == 200, saved.text
        item["version"] = saved.json()["version"]

    switch(online(app__py=APP))
    assert admin.get(f"/api/apps/{item['id']}").json()["deployed"]["changed"]
    # Only what was deployed counts, so nobody can open it behind the back of whoever deployed it.
    assert "no internet access" in calls(admin, address, url) and not asked
    deploy(admin, item)
    address = opened(admin, item)
    assert "200 /hello" in calls(admin, address, url)
    switch(files(app__py=APP))
    deploy(admin, item)
    assert "no internet access" in calls(admin, opened(admin, item), url)


def test_the_switch_in_git():
    on, off = online(app__py="x"), files(app__py="x")
    assert json.loads(from_git(in_git(on)))["internet"] is True
    assert "internet" not in in_git(off) and json.loads(from_git(in_git(off))) == json.loads(off)


def test_shifu_knows_about_apps(admin):
    def around():
        user = admin.get("/api/me").json()
        return app.state.answers._around(user, NewQuestion(question="Go"), [])

    assert "allowed for apps: none yet" in around()
    allow_apps(admin, "all")
    assert "Apps, and their pages in the browser, can use every public web address." in around()
    allow_apps(admin, "none")
    assert "turned off web addresses for apps" in around()


def test_what_shifu_may_put_in_a_page():
    def problem(text, how, *sites):
        return find_problem("index.html", text, {"allow": how, "listed": sites})

    page = '<script src="https://cdn.example.com/a.js"></script><link href="//b.de">'
    assert problem(page, "all") is None and problem(page, "listed", "*.example.com", "b.de") is None
    assert "b.de is not allowed" in problem(page, "listed", "*.example.com")
    assert "cdn.example.com is not allowed" in problem(page, "none", "cdn.example.com", "b.de")
    assert "only load things with https" in problem("<img src='http://b.de/x.png'>", "all")
