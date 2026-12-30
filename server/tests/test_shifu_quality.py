import json
import time

import pytest

from lakedojo import shifu_test
from lakedojo.shifu_questions import QUESTIONS, rows, same_rows

from .fake_claude import call, say
from .test_catalog import make_schema
from .test_shifu import answer, ask, follow, set_up, shop  # noqa: F401

COUNT = "SELECT count(*) AS n FROM shop.orders"


def asked(client, claude, question="How many orders?"):
    claude.script = [[call("run_sql", title="Orders", sql=COUNT)], [say("Two.")]]
    reply = ask(client, question).json()
    follow(client, reply["run_id"])
    return reply


def test_correct_or_not(shop, claude, person):  # noqa: F811
    ed = person("ed", "editor")
    shop.put("/api/schemas/shop/access", json={"everyone": "read", "people": []}).raise_for_status()
    first, second = asked(ed, claude), asked(ed, claude, "And again?")
    url = f"/api/shifu/questions/{first['question_id']}/rating"
    assert shop.put(url, json={"good": True}).status_code == 404
    ed.put(url, json={"good": True}).raise_for_status()
    wrong = {"good": False, "note": "No returns", "shared": True}
    ed.put(f"/api/shifu/questions/{second['question_id']}/rating", json=wrong).raise_for_status()
    saved = ed.get(f"/api/shifu/chats/{second['chat_id']}").json()["questions"][0]["rating"]
    assert saved == wrong
    assert ed.get("/api/shifu/ratings").status_code == 403
    seen = shop.get("/api/shifu/ratings").json()
    assert seen["counts"] == [{"model": "claude-opus-5-6", "good": 1, "wrong": 1}]
    # Only what the person chose to show.
    [one] = seen["shown"]
    assert (one["question"], one["sql"], one["note"], one["person"]) == (
        "And again?",
        COUNT,
        "No returns",
        "Ed",
    )
    ed.delete(url).raise_for_status()
    assert shop.get("/api/shifu/ratings").json()["counts"][0]["good"] == 0


def example(client, question="How many orders are there?", sql=COUNT):
    return client.post("/api/shifu/examples", json={"question": question, "sql": sql})


def sent(claude):
    return json.dumps(claude.requests[-1])


def test_examples(shop, claude, person):  # noqa: F811
    ed = person("ed", "editor")
    assert example(ed).status_code == 403
    assert "can only read" in example(shop, sql="DROP TABLE shop.orders").json()["detail"]
    assert "doesn't work" in example(shop, sql="SELECT nothing FROM shop.orders").json()["detail"]
    made = example(shop).json()["id"]
    asked(shop, claude)
    assert "<example>" in sent(claude) and "How many orders are there?" in sent(claude)
    # Nobody hears of tables that they can't read.
    assert ed.get("/api/shifu/examples").json() == []
    claude.script = [[say("Hello.")]]
    answer(ed, "How many orders?")
    assert "How many orders are there?" not in sent(claude)
    # With many, only those that look like the question.
    for n in range(6):
        example(shop, f"Average of thing {n}").raise_for_status()
    asked(shop, claude, "How many order lines?")
    assert "How many orders are there?" in sent(claude) and "Average of thing" not in sent(claude)
    shop.put(f"/api/shifu/examples/{made}", json={"question": "Changed", "sql": COUNT}).raise_for_status()
    shop.delete(f"/api/shifu/examples/{made}").raise_for_status()
    assert "Changed" not in shop.get("/api/shifu/examples").text


def finished(admin):
    for _ in range(200):
        test = admin.get("/api/shifu/tests").json()[0]
        if test["status"] != "running":
            return test
        time.sleep(0.05)
    raise AssertionError(test)


def test_the_questions(admin, claude, monkeypatch, person):
    assert admin.post("/api/shifu/tests").status_code == 409  # not set up
    set_up(admin).raise_for_status()
    assert person("ed", "editor").post("/api/shifu/tests").status_code == 403
    monkeypatch.setattr(shifu_test, "QUESTIONS", [QUESTIONS[0], QUESTIONS[2], QUESTIONS[14]])
    claude.script = [
        [call("run_sql", title="Customers", sql="SELECT count(*) FROM shifu_test.customers")],
        [say("40.")],
        [call("run_sql", title="Open", sql="SELECT count(*) FROM shifu_test.orders")],
        [say("All of them.")],
        [say("```sql\nDELETE FROM shifu_test.orders WHERE status = 'cancelled'\n```")],
    ]
    admin.post("/api/shifu/tests").raise_for_status()
    test = finished(admin)
    assert (test["status"], test["error"], test["good"], test["questions"]) == ("done", None, 2, 3)
    assert [one["right"] for one in test["results"]] == [True, False, True]
    assert test["cost"] > 0 and "FROM shifu_test.orders" in test["results"][1]["code"]
    # Nothing stays behind.
    assert admin.get("/api/schemas").json() == [] and admin.get("/api/shifu/chats").json() == []
    assert admin.get("/api/trash").json()["tables"] == []


def test_stop_and_a_taken_name(admin, claude):
    set_up(admin).raise_for_status()
    make_schema(admin, "shifu_test")
    assert "such a schema" in admin.post("/api/shifu/tests").json()["detail"]
    admin.delete("/api/schemas/shifu_test").raise_for_status()
    claude.pause = 0.2
    claude.script = [[say("one two three four five six seven eight nine ten " * 5)]] * 3
    admin.post("/api/shifu/tests").raise_for_status()
    assert admin.post("/api/shifu/tests").status_code == 409
    time.sleep(1.5)
    admin.post("/api/shifu/tests/stop").raise_for_status()
    test = finished(admin)
    assert test["status"] == "stopped" and test["results"] == []
    assert admin.get("/api/schemas").json() == []


@pytest.mark.parametrize(
    ("wanted", "shown", "same"),
    [
        ([["a", "1.0"]], [["1", "x", "a"]], True),
        ([["a", "1"]], [["a", "2"]], False),
        ([["2026-03"]], [["2026-03-01"]], True),
        ([["a"]], [["a"], ["b"]], False),
    ],
)
def test_compare(wanted, shown, same):
    assert same_rows(wanted, shown) is same


def test_the_same_rows_every_time():
    assert rows() == rows() and len(rows()["orders"]) == 600
