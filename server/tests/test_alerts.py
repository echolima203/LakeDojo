import json
import smtplib
import threading
import time
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lakedojo import notices
from lakedojo.alerts import NoValue, crosses
from lakedojo.main import app
from lakedojo.schedule import Often, next_run

from .test_catalog import make_schema, make_table
from .test_jobs import item, job, run

HOURLY = {"every": "hour", "minute": 0}
OWN = "http://localhost:8080"


class Service(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.got.append((self.path, json.loads(body)))
        self.send_response(self.server.answers.pop(0) if self.server.answers else 200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_):
        pass


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(notices, "TRY_AGAIN", (0, 0, 0))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    server.got, server.answers = [], []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def mails(monkeypatch):
    """Stands in for smtplib, which has its own tests."""
    sent = []

    class Mail:
        refuse = None

        def __init__(self, host, port, timeout, context=None):
            self.how = [host, port, "tls" if context else "plain"]

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def starttls(self, context):
            self.how.append("starttls")

        def login(self, *who):
            if Mail.refuse:
                raise Mail.refuse
            self.how += who

        def send_message(self, message):
            sent.append((self.how, message))

    monkeypatch.setattr(smtplib, "SMTP", Mail)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Mail)
    monkeypatch.setattr(notices, "TRY_AGAIN", (0,))
    sent_by = type("Sent", (), {"all": sent, "server": Mail})
    yield sent_by


def set_mail(admin, **changes):
    body = {
        "host": "mail.example.com", "port": 587, "encryption": "starttls", "username": "robot",
        "password": "secret pass", "sender": "lakedojo@example.com", "address": OWN,
    } | changes  # fmt: skip
    return admin.put("/api/notifications/mail", json=body)


def channel(admin, service, kind="slack", name=None):
    body = {"name": name or kind, "kind": kind, "url": f"{service.url}/{kind}?key=hidden", "address": OWN}
    reply = admin.post("/api/notifications/channels", json=body)
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def until(found):
    for _ in range(100):
        if result := found():
            return result
        time.sleep(0.05)
    raise AssertionError("it did not come")


def alert(client, sql, limit="100", compare="below", **more):
    body = {"name": "Stock", "sql": sql, "compare": compare, "threshold": limit, "schedule": HOURLY}
    reply = client.post("/api/alerts", json=body | {"zone": "Europe/Paris"} | more)
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def checked(client, alert_id, times):
    def look():
        found = client.get(f"/api/alerts/{alert_id}").json()
        return len(found["checks"]) >= times and not found["busy"] and found

    return until(look)


def test_a_failed_job_tells_its_owner(admin, person, mails, service):
    assert set_mail(admin).status_code == 204
    slack, teams = channel(admin, service), channel(admin, service, "teams")
    bad = item(admin, "Bad", "SELECT CAST('Zebulon' AS INTEGER)")
    made = job(admin, bad, name="Nightly <b>", notify={"mail": True, "channels": [slack, teams, 99_999]})
    failed = run(admin, made)
    link = f"/jobs/{made}/runs/{failed['id']}"
    notice = until(lambda: admin.get("/api/notices").json())[0]
    assert (notice["title"], notice["path"], notice["seen"]) == ("Job failed: Nightly <b>", link, False)
    assert "Zebulon" in notice["text"]
    how, mail = until(lambda: mails.all)[0]
    assert how == ["mail.example.com", 587, "plain", "starttls", "robot", "secret pass"]
    assert mail["To"] == admin.get("/api/me").json()["email"] and OWN + link in mail.get_content()
    got = dict(until(lambda: len(service.got) == 2 and service.got))
    there = f"{OWN}{link}?workspace={admin.get('/api/me').json()['workspace']}"
    assert got["/slack?key=hidden"]["text"] == f"*Job failed: Nightly &lt;b&gt;*\n<{there}|Open>"
    card = got["/teams?key=hidden"]["attachments"][0]["content"]
    assert card["actions"][0]["url"] == there
    # Other people read a channel, so it gets no value from a table.
    assert "Zebulon" not in json.dumps(got) and "Zebulon" in mail.get_content()

    assert admin.get("/api/notices/new").json() == {"new": 1}
    assert person("vi", "viewer").get("/api/notices").json() == []
    admin.post("/api/notices/seen", json={"up_to": notice["id"]}).raise_for_status()
    assert admin.get("/api/notices/new").json() == {"new": 0}


def test_success_only_when_asked(admin):
    good = item(admin, "Good", "SELECT 1")
    run(admin, job(admin, good))
    run(admin, job(admin, good, name="Loud", notify={"good": True}))
    assert [n["title"] for n in until(lambda: admin.get("/api/notices").json())] == ["Job done: Loud"]


def test_alert_tells_once(admin, service):
    make_schema(admin)
    make_table(admin, "sales", "stock", b"product,amount\npen,150\n").raise_for_status()
    where = {"mail": False, "channels": [channel(admin, service)], "good": True}
    made = alert(
        admin, "SELECT product, min(amount) AS n FROM sales.stock GROUP BY 1", column="N", notify=where
    )
    assert checked(admin, made, 1)["state"] == "fine" and admin.get("/api/notices").json() == []

    def change(sql, times):
        reply = admin.post("/api/runs", json={"id": uuid.uuid4().hex, "sql": sql})
        assert reply.json()["status"] == "done", reply.text
        admin.post(f"/api/alerts/{made}/check").raise_for_status()
        return checked(admin, made, times)["state"]

    assert change("UPDATE sales.stock SET amount = 40", 2) == "raised"
    assert change("UPDATE sales.stock SET amount = 30", 3) == "raised"
    assert change("UPDATE sales.stock SET amount = 100", 4) == "fine"
    titles = [notice["title"] for notice in admin.get("/api/notices").json()]
    assert titles == ["Fine again: Stock", "Alert: Stock"]
    texts = [body["text"] for _, body in until(lambda: len(service.got) == 2 and service.got)]
    assert "The value is 40. That is below 100." in "".join(texts)
    assert "alert" in {name["kind"] for name in admin.get("/api/names").json()}


def test_an_alert_that_can_not_be_checked(admin):
    made = alert(admin, "SELECT NULL")
    assert checked(admin, made, 1)["last_check"]["error"] == "The query found no value."
    assert "can't be checked" in admin.get("/api/notices").json()[0]["title"]
    assert "no column x" in checked(admin, alert(admin, "SELECT 1", column="x"), 1)["last_check"]["error"]
    assert "not a number" in checked(admin, alert(admin, "SELECT 'a'"), 1)["last_check"]["error"]
    for sql, problem in (("DROP TABLE sales.people", "only read"), ("SELEC", "")):
        body = {"name": "x", "sql": sql, "compare": "above", "threshold": "1", "schedule": HOURLY}
        reply = admin.post("/api/alerts", json=body | {"zone": "UTC"})
        assert reply.status_code == 422 and problem in reply.json()["detail"]


def test_alerts_run_on_their_schedule_and_are_private(admin, person):
    made = alert(admin, "SELECT 1")
    checked(admin, made, 1)
    with app.state.pool.connection() as db:
        db.execute("UPDATE alerts SET next_run_at = now() - interval '1 hour'")
    assert checked(admin, made, 2)["next_run_at"]
    eve = person("eve", "editor")
    assert eve.get("/api/alerts").json() == []
    for method, path in (("GET", ""), ("DELETE", ""), ("POST", "/check"), ("PUT", "/paused")):
        body = {"paused": True} if method == "PUT" else None
        assert eve.request(method, f"/api/alerts/{made}{path}", json=body).status_code == 404
    admin.put(f"/api/alerts/{made}/paused", json={"paused": True}).raise_for_status()
    assert admin.get(f"/api/alerts/{made}").json()["next_run_at"] is None
    admin.delete(f"/api/alerts/{made}").raise_for_status()
    assert admin.get(f"/api/alerts/{made}").status_code == 404


def test_only_admins_set_it_up_and_secrets_stay_hidden(admin, person, mails, service):
    set_mail(admin).raise_for_status()
    made = channel(admin, service)
    shown = admin.get("/api/notifications")
    assert (
        "secret pass" not in shown.text
        and "hidden" not in shown.text
        and shown.json()["mail"]["has_password"]
    )
    eve = person("eve", "editor")
    assert eve.get("/api/notifications").status_code == set_mail(eve).status_code == 403
    assert eve.get("/api/notifications/choices").json()["channels"] == [
        {"id": made, "name": "slack", "kind": "slack"}
    ]
    # A saved password never goes to another server.
    assert set_mail(admin, password=None, sender="other@example.com").status_code == 204
    assert set_mail(admin, password=None, host="evil.example.com").status_code == 422
    admin.post("/api/notifications/mail/test").raise_for_status()
    assert "test" in mails.all[-1][1].get_content()


def test_what_goes_wrong_is_shown(admin, mails, service, monkeypatch):
    set_mail(admin).raise_for_status()
    mails.server.refuse = smtplib.SMTPAuthenticationError(535, b"no")
    assert "does not accept this user name" in admin.post("/api/notifications/mail/test").json()["detail"]
    made = channel(admin, service)
    service.answers = [404]
    assert "404" in admin.post(f"/api/notifications/channels/{made}/test").json()["detail"]
    # A service that is busy gets it again.
    monkeypatch.setattr(notices, "TRY_AGAIN", (0, 0, 0))
    service.got.clear()
    service.answers = [503, 429]
    run(admin, job(admin, item(admin, "Bad", "SELECT x"), notify={"channels": [made]}))
    until(lambda: len(service.got) == 3)
    until(lambda: "user name" in (admin.get("/api/notifications").json()["mail"]["problem"] or ""))
    assert admin.get("/api/notifications").json()["channels"][0]["problem"] is None


@pytest.mark.parametrize(
    ("value", "compare", "limit", "expected"),
    [("9", "below", "10", True), ("10.0", "equal", "10", True), ("10", "above", "10", False),
     ("late", "equal", "late", True), ("late", "different", "fine", True), ("1e3", "above", "999.5", True)],
)  # fmt: skip
def test_compare(value, compare, limit, expected):
    assert crosses(value, compare, limit) is expected
    with pytest.raises(NoValue):
        crosses("nan", "above", "1")


def test_every_few_minutes():
    after = datetime(2026, 12, 29, 23, 57, 30, tzinfo=UTC)
    assert next_run(Often(every="minutes", minutes=15), "Asia/Kolkata", after) == datetime(
        2026, 12, 30, tzinfo=UTC
    )
