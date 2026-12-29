"""Reading a web API, from a stand-in that answers as several real services do."""

import base64
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from lakedojo.main import app
from lakedojo.remote_rest import understand

from .test_catalog import make_schema
from .test_connections import sql
from .test_jobs import item, job, run

ORDERS = [
    {
        "id": n,
        "total": n * 1.5,
        "code": f"00{n}",
        "paid": n % 2 == 0,
        "updated_at": f"2026-01-{n:02}T10:00:00Z",
        "customer": {"name": f"Zoé {n}", "tags": ["a", "b"]},
    }
    for n in range(1, 26)
]


class Api:
    def __init__(self) -> None:
        self.asked, self.busy, self.token = [], 0, "token-number-1"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked.append(self.path)
                outer.answer(self)

            def do_POST(self):
                form = dict(parse_qsl(self.rfile.read(int(self.headers["content-length"])).decode()))
                basic = "Basic " + base64.b64encode(b"client:very-secret").decode()
                known = self.headers["authorization"] == basic or form.get("client_secret") == "very-secret"
                if form.get("scope") == "in the form":
                    known = form.get("client_secret") == "very-secret"
                if not known:
                    return self.reply({"error": "invalid_client", "error_description": "Unknown client"}, 401)
                self.reply({"access_token": outer.token})

            def reply(self, body, status=200, kind="application/json", **headers):
                data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(status)
                for name, value in ({"content-type": kind} | headers).items():
                    self.send_header(name.replace("_", "-"), value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.root = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, to) -> None:
        url = urlsplit(to.path)
        given = dict(parse_qsl(url.query))
        path, reply = unquote(url.path).removeprefix("/v2"), to.reply
        ways = (
            to.headers["authorization"] in (f"Bearer {self.token}", "Bearer very-secret"),
            to.headers["authorization"] == "Basic " + base64.b64encode(b"ada:very-secret").decode(),
            to.headers["x-api-key"] == "very-secret",
            given.get("api_key") == "very-secret",
        )
        if not any(ways):
            return reply({"error": {"message": "Bad key very-secret"}}, 401)
        size = 10
        page = int(given.get("page", 1))
        some = ORDERS[(page - 1) * size : page * size]
        more = page * size < len(ORDERS)
        here = f"{self.root}/v2{path}"
        match path:
            case "/plain":
                since = given.get("updated_since", "")
                reply([one for one in ORDERS if one["updated_at"] > since])
            case "/link":
                link = {"link": f'<{here}?page={page + 1}>; rel="next"'} if more else {}
                reply(some, **link)
            case "/odata":
                reply(
                    {"@odata.context": "x", "value": some}
                    | ({"@odata.nextLink": f"odata?page={page + 1}"} if more else {})
                )
            case "/sap":
                reply({"d": {"results": some} | ({"__next": f"{here}?page={page + 1}"} if more else {})})
            case "/links":
                reply(
                    {
                        "data": some,
                        "links": {"next": {"href": f"/v2/links?page={page + 1}"} if more else None},
                    }
                )
            case "/cursor":
                at = int(given.get("cursor", 0))
                reply(
                    {
                        "ok": True,
                        "found": {"orders": ORDERS[at : at + 7], "cursor": at + 7 if at + 7 < 25 else ""},
                    }
                )
            case "/after":
                at = int(given.get("starting_after", 0))
                reply({"object": "list", "data": ORDERS[at : at + 7], "has_more": at + 7 < 25})
            case "/pages":
                reply({"orders": some} if some else {"error": "no such page"}, 200 if some else 404)
            case "/offset":
                at = int(given.get("skip", 0))
                reply({"total": 25, "items": ORDERS[at : at + 4]})
            case "/same":
                reply(ORDERS[:3])
            case "/circle":
                reply({"data": ORDERS[:3], "next": f"{here}?again=1"})
            case "/one":
                reply({"id": 7, "lines": [{"n": 1}, {"n": 2}]})
            case "/words":
                reply(["a", "b"])
            case "/none":
                reply({"data": []})
            case "/csv":
                reply("day,n\n2026-01-01,1\n2026-01-02,2\n", kind="text/csv; charset=utf-8")
            case "/html":
                reply("<html>", kind="text/html")
            case "/broken":
                reply({"errors": [{"detail": "Something\n is wrong with very-secret"}]}, 500)
            case "/busy":
                self.busy -= 1
                reply({}, 429, retry_after="1") if self.busy >= 0 else reply(ORDERS[:2])
            case "/later":
                reply({}, 429, retry_after="3600")
            case "/moved":
                reply("", 302, location="/v2/plain")
            case "/away":
                reply("", 302, location="http://localhost:1/v2/plain")
            case "/leak":
                reply({"data": ORDERS[:2], "next": "http://169.254.169.254/v2/x"})
            case "/outside":
                reply({"data": ORDERS[:2], "next": "/v1/secret"})
            case "/slow":
                time.sleep(20)
            case _:
                reply({"message": "Not found"}, 404)


@pytest.fixture(scope="module")
def service():
    api = Api()
    yield api
    api.server.shutdown()


@pytest.fixture
def settings(service):
    return {
        "name": "shop", "kind": "rest", "host": "127.0.0.1", "port": service.port, "database": "v2",
        "username": "bearer", "password": "very-secret", "encryption": "none",
    }  # fmt: skip


@pytest.fixture
def shop(admin, settings):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    reply = admin.post("/api/connections", json=settings)
    assert reply.status_code == 201, reply.text


def test_signing_in(admin, shop, settings, service):
    ways = {
        "bearer": "very-secret",
        "header X-API-Key": "very-secret",
        "query api_key": "very-secret",
        "basic ada": "very-secret",
        f"oauth client {service.root}/token": "very-secret",
        f"oauth client {service.root}/token in the form": "very-secret",
    }
    for number, (way, secret) in enumerate(ways.items()):
        new = settings | {"name": f"way{number}", "username": way, "password": secret}
        reply = admin.post("/api/connections", json=new)
        assert reply.status_code == 201, (way, reply.text)
        assert sql(admin, f"SELECT count(*) FROM remote_api('way{number}', 'plain')")["rows"] == [["25"]], way
        refused = admin.post("/api/connections", json=new | {"name": "other", "password": "wrong"})
        assert refused.status_code == 422, way
    assert "Unknown client" in refused.json()["detail"]
    for way in ("none", "bearer"):
        refused = admin.post(
            "/api/connections", json=settings | {"name": "x", "username": way, "password": "no"}
        )
        assert "doesn't accept this sign-in" in refused.json()["detail"]
    assert (
        admin.post("/api/connections", json=settings | {"name": "x", "username": "magic"}).status_code == 422
    )


def test_a_token_that_ends(admin, shop, settings, service):
    way = f"oauth client {service.root}/token"
    assert admin.post("/api/connections", json=settings | {"name": "app", "username": way}).status_code == 201
    service.token = "token-number-2"
    try:
        assert sql(admin, "SELECT count(*) FROM remote_api('app', 'plain')")["rows"] == [["25"]]
    finally:
        service.token = "token-number-1"


@pytest.mark.parametrize(
    "path",
    [
        "/plain",
        "link",
        "/odata",
        "/sap",
        "/links",
        "/cursor\nrows: found.orders\nnext: found.cursor as cursor",
        "/after\nnext: last.id as starting_after",
        "/pages\npage: page",
        "/pages\nPage: page from 1",
        "/offset\noffset: skip",
        "/moved",
    ],
)
def test_all_pages(admin, shop, path):
    result = sql(
        admin,
        f"""SELECT count(*), count(DISTINCT id), sum(total), min(code), max(updated_at)
            FROM remote_api('shop', '{path}')""",
    )
    assert result["error"] is None, result["error"]
    assert result["rows"] == [["25", "25", "487.5", "001", "2026-01-25 10:00:00+00"]]


def test_types_and_nested_values(admin, shop):
    result = sql(admin, "SELECT * FROM remote_api('shop', '/plain') ORDER BY id LIMIT 1")
    assert [(one["name"], one["type"]) for one in result["columns"]] == [
        ("id", "whole number"),
        ("total", "decimal number"),
        ("code", "text"),
        ("paid", "yes/no"),
        ("updated_at", "date and time"),
        ("customer", "text"),
    ]
    assert json.loads(result["rows"][0][5]) == ORDERS[0]["customer"]
    name = "SELECT customer->>'$.name' FROM remote_api('shop', '/plain') WHERE id = 3"
    assert sql(admin, name)["rows"] == [["Zoé 3"]]
    assert sql(admin, "FROM remote_api('shop', '/one')")["rows"] == [["7", '[{"n": 1}, {"n": 2}]']]
    assert sql(admin, "FROM remote_api('shop', '/one\nrows: lines')")["rows"] == [["1"], ["2"]]
    assert sql(admin, "FROM remote_api('shop', '/words')")["rows"] == [["a"], ["b"]]
    assert sql(admin, "FROM remote_api('shop', '/csv')")["rows"] == [["2026-01-01", "1"], ["2026-01-02", "2"]]


@pytest.mark.parametrize(
    ("path", "words"),
    [
        ("/none", "has no rows"),
        ("/html", "The answer is text/html"),
        ("/broken", "error 500: Something is wrong with …"),
        ("/nothing", "error 404: Not found"),
        ("/later", "asks to wait 3600 seconds"),
        ("/same\npage: page", "gives the same page again"),
        ("/circle", "go in a circle"),
        ("/away", "outside this connection"),
        ("/leak", "outside this connection"),
        ("/outside", "outside this connection"),
        ("/cursor\nrows: orders", "At the top it has: ok, found"),
        ("/plain\nhello", "is not clear"),
        ("SELECT * FROM orders", "Write a path"),
        ("/../v1/secret", "Write a path"),
        ("/%2e%2e/v1/secret", "Write a path"),
        ("//evil.example/x", "Write a path"),
        ("/{since}/x", "must be the value of a parameter"),
    ],
)
def test_what_it_says(admin, shop, service, path, words):
    service.asked.clear()
    error = sql(admin, f"FROM remote_api('shop', '{path}')")["error"]
    assert words in error and "very-secret" not in error
    assert all(one.startswith("/v2") for one in service.asked)


def test_a_busy_service(admin, shop, service):
    service.busy = 2
    assert len(sql(admin, "FROM remote_api('shop', '/busy')")["rows"]) == 2


def test_the_first_rows(admin, shop, service, person):
    service.asked.clear()
    shown = admin.get("/api/connections/shop/try", params={"path": "/link"}).json()
    assert len(shown["rows"]) == 25 and shown["columns"][0] == {"name": "id", "type": "whole number"}
    assert admin.get("/api/connections/shop/tables").json() == []
    assert admin.get("/api/connections/shop/try", params={"path": "/none"}).status_code == 422
    bob = person("bob", "viewer")
    assert bob.get("/api/connections/shop/try", params={"path": "/link"}).status_code == 404
    assert "is a web API" in sql(admin, "FROM shop.a.b")["error"]


def test_copied_by_a_job(admin, shop, service):
    make_schema(admin)
    copy = """COPY INTO sales.orders
        FROM remote_api('shop', '/plain?a=1&updated_since={since}')
        NEW ROWS BY updated_at KEY id"""
    job_id = job(admin, item(admin, "Copy", copy))
    service.asked.clear()
    assert run(admin, job_id)["error"] is None
    assert service.asked[-1] == "/v2/plain?a=1"
    ORDERS.append(ORDERS[0] | {"id": 100, "updated_at": "2026-02-01T10:00:00Z"})
    try:
        # The second time nothing is new, and that is fine too.
        for _ in range(2):
            assert run(admin, job_id)["error"] is None
        # A little earlier than the newest row, for rows that were saved late there.
        assert "updated_since=2026-02-01T09%3A50%3A00Z" in service.asked[-1]
        assert admin.get("/api/schemas/sales/tables/orders").json()["row_count"] == 26
    finally:
        ORDERS.pop()


def test_stop(admin, shop):
    run_id, done = str(uuid.uuid4()), {}
    slow = "FROM remote_api('shop', '/slow')"

    def work():
        done.update(admin.post("/api/runs", json={"id": run_id, "sql": slow}).json())

    thread = threading.Thread(target=work)
    started = time.monotonic()
    thread.start()
    time.sleep(1)
    assert admin.post(f"/api/runs/{run_id}/stop").status_code == 204
    thread.join(15)
    assert done["status"] == "stopped" and time.monotonic() - started < 6


def test_understand():
    ask = understand("orders?x=1\n rows: a.b \n\nnext: @odata.nextLink")
    assert (ask.path, ask.rows, ask.next, ask.parameter) == (
        "/orders?x=1",
        ["a", "b"],
        ["@odata", "nextLink"],
        "",
    )
    assert (understand("/x\npage: p from 0").start, understand("/x\npage: p").start) == (0, 1)
