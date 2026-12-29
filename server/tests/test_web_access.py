import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lakedojo import web_access
from lakedojo.main import app
from lakedojo.shifu import NewQuestion

from . import test_jobs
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
