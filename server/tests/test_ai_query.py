import json
import threading
import time
import uuid

import pytest

from lakedojo import ai_query
from lakedojo.main import app

from . import test_jobs
from .fake_claude import KEY, say
from .fake_service import FakeService
from .test_catalog import make_schema, make_table
from .test_notebooks import notebook, run, start
from .test_shifu import set_up

ROWS = "id,note\n" + "".join(f"{i},note {i % 30}\n" for i in range(60)) + "60,\n"


@pytest.fixture
def service():
    fake = FakeService()
    fake.think = lambda prompt: prompt.upper()
    yield fake
    fake.close()


@pytest.fixture
def shop(admin, service):
    make_schema(admin, "shop")
    make_table(admin, "shop", "notes", ROWS)
    assert add(admin, service).status_code == 201
    service.asked.clear()
    return admin


def add(admin, service, name="small", **changes):
    given = {"name": name, "service": "other", "address": service.address, "model": "small:7b"}
    return admin.post("/api/ai-models", json=given | {"key": service.key} | changes)


def sql(client, text, agreed=0):
    reply = client.post("/api/runs", json={"id": str(uuid.uuid4()), "sql": text, "agreed": agreed})
    assert reply.status_code == 200, reply.text
    return reply.json()


def spent(admin):
    return admin.get("/api/costs?of=ai_query").json()


def test_models(admin, person, service, claude):
    assert "does not accept the key" in add(admin, service, key="wrong").json()["detail"]
    assert "can't reach" in add(admin, service, address="http://127.0.0.1:1/v1").json()["detail"]
    assert add(admin, service, name="two words").status_code == 422
    made = add(admin, service).json()["id"]
    assert add(admin, service).status_code == 409
    # The key is known for this address, and goes to no other one.
    assert add(admin, service, name="again", key=None).status_code == 201
    other = service.address.replace("127.0.0.1", "localhost")
    assert (
        "does not accept the key" in add(admin, service, name="x", key=None, address=other).json()["detail"]
    )
    shown = admin.get("/api/ai-models/settings")
    assert "other-key" not in shown.text and [m["name"] for m in shown.json()["models"]] == ["again", "small"]

    vi = person("vi", "viewer")
    assert vi.get("/api/ai-models").json()["models"][1] == {
        "name": "small", "model": "small:7b", "sent_to": service.address.split("/")[2]
    }  # fmt: skip
    assert vi.get("/api/ai-models/settings").status_code == 403
    assert add(vi, service, name="mine").status_code == 403
    assert admin.delete(f"/api/ai-models/{made}").status_code == 204
    assert [m["name"] for m in vi.get("/api/ai-models").json()["models"]] == ["again"]
    limits = {"ask_above": 5, "at_most": 3}
    assert admin.put("/api/ai-models/limits", json=limits).status_code == 422


def test_claude_with_the_key_of_shifu(admin, claude):
    given = {"name": "haiku", "service": "claude", "model": "claude-haiku-5-5"}
    assert "Enter a Claude API key" in admin.post("/api/ai-models", json=given).json()["detail"]
    set_up(admin)
    assert admin.get("/api/ai-models/settings").json()["shifu"]["service"] == "claude"
    assert admin.post("/api/ai-models", json=given).status_code == 201
    claude.script += [[say("Hello there")], "refusal"]
    done = sql(admin, "SELECT ai_query('haiku', 'Say hello') AS answer")
    assert done["rows"] == [["Hello there"]] and "less than $0.01" in done["note"]
    [asked] = claude.requests
    assert asked["model"] == "claude-haiku-5-5" and asked["messages"][0]["content"] == "Say hello"
    refused = sql(admin, "SELECT ai_query('haiku', 'Something bad') AS answer")
    assert refused["error"] is None, refused["error"]
    assert refused["rows"] == [[None]] and "declined 1, and left it empty" in refused["note"]
    costs = spent(admin)
    assert costs["questions"] == 2 and costs["cost"] == pytest.approx(2 * (100 * 0.1 + 20 * 0.5) / 1e6)
    assert admin.get("/api/costs").json()["questions"] == 0
    assert KEY not in admin.get("/api/ai-models/settings").text


def test_a_column(shop, service):
    ask = "SELECT id, ai_query('small', note) AS answer FROM shop.notes ORDER BY id"
    first = sql(shop, ask)
    # Nothing left yet. The same text counts once, and nothing is asked for an empty one.
    assert first["status"] == "failed" and first["needs_yes"] == 30 and not service.asked
    assert "sends 30 questions to small (127.0.0.1" in first["error"]
    done = sql(shop, ask, agreed=30)
    assert done["status"] == "done", done["error"]
    assert done["rows"][31] == ["31", "NOTE 1"] and done["rows"][60] == ["60", None]
    assert sorted(service.asked) == sorted(f"note {i}" for i in range(30))
    assert done["note"] == "30 questions to AI models, 360 tokens."
    assert spent(shop)["questions"] == 30 and spent(shop)["models"][0]["cost"] is None
    # A few need no yes, and a filter on the answer works.
    few = sql(shop, "SELECT id FROM shop.notes WHERE id < 5 AND ai_query('small', note) = 'NOTE 3'")
    assert few["rows"] == [["3"]] and len(service.asked) == 35


def test_saves_answers(shop, service):
    ask = "ai_query('small', 'Is it ' || note) AS answer FROM shop.notes WHERE id"
    made = sql(shop, f"CREATE TABLE shop.answers AS SELECT id, {ask} < 4")
    assert made["status"] == "done", made["error"]
    assert made["row_count"] == 4 and len(service.asked) == 4
    more = sql(shop, f"INSERT INTO shop.answers SELECT id, {ask} BETWEEN 4 AND 5")
    assert more["row_count"] == 2 and len(service.asked) == 6
    again = sql(shop, f"CREATE OR REPLACE TABLE shop.answers AS SELECT id, {ask} < 40")
    assert again["needs_yes"] == 30 and len(service.asked) == 6
    assert sql(shop, "SELECT count(*) FROM shop.answers")["rows"] == [["6"]]


def test_where_it_does_not_work(shop, service):
    ask = "SELECT ai_query('small', note) AS answer FROM shop.notes"
    assert "A view can't use ai_query" in sql(shop, f"CREATE VIEW shop.v AS {ask}")["error"]
    changed = sql(shop, "UPDATE shop.notes SET note = ai_query('small', note)")
    assert "UPDATE and DELETE can't" in changed["error"]
    assert "not available" in sql(shop, "SELECT lakedojo_ask('x', 'small', 'hi')")["error"]
    unknown = sql(shop, "SELECT ai_query('large', 'hi')")["error"]
    assert unknown == "There is no AI model called large. You can use: small."
    content = json.dumps({"widgets": [{"id": "a", "type": "table", "title": "A", "sql": ask}]})
    board = shop.post("/api/items", json={"kind": "dashboard", "name": "B", "content": content})
    if board.status_code == 201:
        shown = shop.post(f"/api/dashboards/{board.json()['id']}/data", json={"widget": "a"})
        assert shown.status_code != 200 or "doesn't work here" in shown.text
    assert not service.asked


def test_limits(shop, service):
    shop.put("/api/ai-models/limits", json={"ask_above": 2, "at_most": 10}).raise_for_status()
    ask = "SELECT ai_query('small', note) FROM shop.notes WHERE id < {}"
    assert sql(shop, ask.format(3))["needs_yes"] == 3
    assert "needs more than 10 questions" in sql(shop, ask.format(20), agreed=20)["error"]
    # A question that uses an answer can't be counted before.
    nested = "SELECT ai_query('small', 'x' || ai_query('small', note)) FROM shop.notes WHERE id < 2"
    failed = sql(shop, nested)
    assert "more questions than the" in failed["error"] or failed["needs_yes"] == 3


def test_goes_on_after_a_failure(shop, service, monkeypatch):
    monkeypatch.setattr(ai_query, "WAITS", ())
    broken = threading.Event()
    service.think = lambda prompt: 429 if prompt == "note 9" and not broken.is_set() else prompt.upper()
    ask = "SELECT ai_query('small', note) FROM shop.notes WHERE id < 12"
    failed = sql(shop, ask)
    assert failed["status"] == "failed" and "allows no more questions right now" in failed["error"]
    time.sleep(0.5)
    known = {one for one in service.asked if one != "note 9"}
    broken.set()
    service.asked.clear()
    assert sql(shop, ask)["status"] == "done"
    assert not known & set(service.asked) and "note 9" in service.asked
    # After it worked, the same query asks again.
    service.asked.clear()
    assert sql(shop, ask)["status"] == "done" and len(service.asked) == 12


def test_waits_when_the_service_is_busy(shop, service, monkeypatch):
    monkeypatch.setattr(ai_query, "WAITS", (0.1, 0.1))
    turns = iter([429, 503])
    service.think = lambda prompt: next(turns, "fine")
    assert sql(shop, "SELECT ai_query('small', 'hi')")["rows"] == [["fine"]]


def test_stops(shop, service):
    service.think = lambda prompt: time.sleep(0.3) or "x"
    run_id, found = str(uuid.uuid4()), {}
    body = {"id": run_id, "sql": "SELECT ai_query('small', note) FROM shop.notes", "agreed": 100}
    thread = threading.Thread(target=lambda: found.update(shop.post("/api/runs", json=body).json()))
    thread.start()
    while not service.asked:
        time.sleep(0.05)
    shop.post(f"/api/runs/{run_id}/stop").raise_for_status()
    thread.join(10)
    assert found["status"] == "stopped"
    time.sleep(0.6)
    sent = len(service.asked)
    assert sent < 30
    time.sleep(0.5)
    assert len(service.asked) == sent and spent(shop)["questions"] == sent


@pytest.mark.usefixtures("python")
def test_python(shop, service):
    book = notebook(shop)
    status, shown = run(shop, book, 'print(ai_query("small", "hello"))')
    assert status == "done", shown
    assert shown[0]["text"] == "HELLO\n" and shown[-1]["text"] == "1 question to AI models, 12 tokens."
    code = """import pandas as pd
notes = pd.Series(["a", None, "b", "a"], index=[5, 6, 7, 8])
answers = ai_query("small", notes)
print(list(answers.index), list(answers), ai_query("small", ["c"]))"""
    status, shown = run(shop, book, code)
    assert shown[0]["text"] == "[5, 6, 7, 8] ['A', None, 'B', 'A'] ['C']\n", shown
    service.asked.clear()
    many = "print(len(ai_query('small', [str(i) for i in range(50)]{})))"
    status, shown = run(shop, book, many.format(""))
    assert status == "failed" and "add at_most=50 to ai_query" in shown[0]["text"] and not service.asked
    status, shown = run(shop, book, many.format(", at_most=50"))
    assert status == "done" and len(service.asked) == 50
    # A loop counts as well.
    loop = "for i in range(30):\n    ai_query('small', f'loop {i}')"
    status, shown = run(shop, book, loop)
    assert status == "failed" and "at_most=21" in shown[0]["text"]
    status, shown = run(shop, book, "ai_query('large', 'x')")
    assert "There is no AI model called large" in shown[0]["text"]


@pytest.mark.usefixtures("python")
def test_sql_cells(shop, service):
    book = notebook(shop)
    ask = "SELECT ai_query('small', note) AS answer FROM shop.notes"
    status, shown = run(shop, book, ask, kind="sql", name="df")
    assert status == "failed" and shown[0]["type"] == "agree" and shown[0]["questions"] == 30
    body = {"type": "sql", "source": ask, "name": "df", "agreed": 30}
    started = shop.post(f"/api/notebooks/{book}/cells/c0/run", json=body)
    events = [
        json.loads(x) for x in shop.get(f"/api/notebooks/runs/{started.json()['id']}").text.splitlines()
    ]
    assert events[-1]["status"] == "done" and any("30 questions" in e.get("text", "") for e in events)
    assert "61" in run(shop, book, "print(len(df))")[1][0]["text"]


@pytest.mark.usefixtures("python")
def test_stops_python(shop, service):
    service.think = lambda prompt: time.sleep(0.3) or "x"
    book = notebook(shop)
    code = "ai_query('small', [str(i) for i in range(100)], at_most=100)"
    run_id = start(shop, book, code).json()["id"]
    while not service.asked:
        time.sleep(0.05)
    shop.post(f"/api/notebooks/runs/{run_id}/stop").raise_for_status()
    end = json.loads(shop.get(f"/api/notebooks/runs/{run_id}").text.splitlines()[-1])
    assert end["status"] == "stopped"
    time.sleep(0.8)
    sent = len(service.asked)
    time.sleep(0.5)
    assert len(service.asked) == sent < 100


def test_shifu_hears_of_the_models(shop):
    from lakedojo.ai_models import for_shifu

    with app.state.pool.connection() as db:
        assert for_shifu(db) == "The models for ai_query are: small."


@pytest.mark.usefixtures("python")
def test_in_a_job(shop, service):
    """Nobody is there to say yes, so a job asks as much as its owner put in it."""
    ask = "SELECT id, ai_query('small', note) AS answer FROM shop.notes"
    query = test_jobs.item(shop, "Ask", f"CREATE OR REPLACE TABLE shop.answers AS {ask}")
    cells = [
        {"id": "a", "type": "sql", "source": ask, "name": "df"},
        {"id": "b", "type": "python", "source": "print(len(df), ai_query('small', 'hello'))", "name": ""},
    ]
    book = test_jobs.item(shop, "Ask in cells", json.dumps({"cells": cells}), "notebook")
    done = test_jobs.run(shop, test_jobs.job(shop, query, book))
    assert done["status"] == "done", done
    assert "HELLO" in json.dumps(done)
    assert sql(shop, "SELECT count(answer) FROM shop.answers")["rows"][0][0] not in (0, "0")
    assert "HELLO" in {prompt.upper() for prompt in service.asked}
