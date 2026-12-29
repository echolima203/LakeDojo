import json

import pytest

from lakedojo import other_models
from lakedojo.claude import TOOLS
from lakedojo.other_models import Thoughts, mismatch, translate

from .fake_claude import KEY, call, say
from .fake_service import FakeService
from .test_catalog import make_schema, make_table
from .test_shifu import SECRET, answer, set_up


@pytest.fixture
def service():
    fake = FakeService()
    yield fake
    fake.close()


def use(admin, service, **changes):
    other = {"address": service.address, "model": "small:7b", "key": service.key, "images": False}
    settings = {
        "service": "other",
        "other": other | changes,
        "model": "claude-opus-5-6",
        "share_values": False,
    }
    return admin.put("/api/shifu/settings", json=settings)


@pytest.fixture
def shop(admin, service):
    make_schema(admin, "shop")
    make_table(admin, "shop", "orders", SECRET)
    assert use(admin, service).status_code == 204
    return admin


def test_settings(admin, person, service, claude):
    refused = lambda **changes: use(admin, service, **changes).json()["detail"]  # noqa: E731
    assert "does not accept the key" in refused(key="wrong")
    assert "address is not complete" in refused(address=service.address.removesuffix("/v1"))
    assert "can't reach" in refused(address="http://127.0.0.1:1/v1")
    assert use(admin, service, address="ftp://example.com").status_code == 422
    assert use(admin, service, address="http://user:pass@example.com").status_code == 422
    service.pong = 400
    assert "needs a model that can use tools" in refused()
    service.pong = [say("hello")]
    assert "needs a model that can use tools" in refused()
    assert admin.get("/api/shifu/status").json()["ready"] is False
    service.pong = [call("ping", text="hello")]
    assert use(admin, service).status_code == 204
    # The key stays with its address, and never comes back out.
    assert use(admin, service, key=None).status_code == 204
    shown = admin.get("/api/shifu/settings")
    assert "other-key" not in shown.text and shown.json()["other"]["has_key"] is True
    status = person("vi", "viewer").get("/api/shifu/status").json()
    assert status["ready"] is True and status["model"] == "small:7b"
    assert status["sent_to"] == service.address.split("/")[2]
    other = FakeService()
    assert "does not accept the key" in use(admin, other, key=None).json()["detail"]
    other.close()
    # Both are remembered, so that switching back is easy.
    assert set_up(admin, api_key=KEY).status_code == 204
    assert admin.get("/api/shifu/status").json()["sent_to"] == "Anthropic"
    assert use(admin, service, key=None).status_code == 204
    assert set_up(admin, api_key=None).status_code == 204
    admin.delete("/api/shifu/settings/key")
    assert admin.get("/api/shifu/status").json()["ready"] is False


def test_answers_with_tools(shop, service):
    service.script = [
        [
            say("Let me look."),
            call("describe_tables", tables=["shop.orders"]),
            call("run_sql", title="All", sql="SELECT * FROM shop.orders"),
        ],
        [say("Two orders.")],
    ]
    chat, events = answer(shop, "How many orders?")
    assert [e["type"] for e in events if e["type"] != "text"] == ["looked", "sql", "result", "end"]
    assert events[-1]["status"] == "done"
    sent = json.dumps(service.requests)
    assert "You are Shifu" in sent and "Zebulon" not in sent
    *_, asked, first, second = service.requests[-1]["messages"]
    assert [c["id"] for c in asked["tool_calls"]] == [first["tool_call_id"], second["tool_call_id"]]
    assert "amount (text)" in first["content"]
    costs = shop.get("/api/costs").json()
    assert costs["questions"] == 1 and costs["cost"] == 0
    assert costs["models"] == [
        {"model": "small:7b", "questions": 1, "cost": None, "read": 120, "read_from_cache": 80, "written": 40}
    ]


def test_wrong_calls_are_sent_back(shop, service):
    wrong = [
        call("run_sql", title="No SQL"),
        call("nothing", a=1),
        {"type": "tool_use", "id": "x", "name": "run_sql", "input": '{"title": '},
        call("run_sql", title="T", sql="DROP TABLE shop.orders"),
    ]
    service.script = [wrong, [say("Sorry.")]]
    _, events = answer(shop, "Go")
    assert events[-1]["status"] == "done"
    told = [m["content"] for m in service.requests[-1]["messages"] if m["role"] == "tool"]
    assert "sql is missing" in told[0] and "no tool called nothing" in told[1]
    assert "not valid JSON" in told[2] and "only run a SELECT" in told[3]


def test_a_chat_goes_on_with_another_model(shop, service, claude):
    service.script = [[call("describe_tables", tables=["shop.orders"])], [say("Look.")]]
    chat, _ = answer(shop, "What is in it?")
    set_up(shop)
    claude.script = [[call("describe_tables", tables=["shop.orders"])], [say("The same.")]]
    _, events = answer(shop, "Is that all?", chat_id=chat)
    assert events[-1]["status"] == "done"
    use(shop, service, key="other-key")
    service.script = [[say("Yes.")]]
    answer(shop, "Sure?", chat_id=chat)
    messages = service.requests[-1]["messages"]
    ids = [c["id"] for m in messages for c in m.get("tool_calls", [])]
    assert ids == [m["tool_call_id"] for m in messages if m["role"] == "tool"] and len(ids) == 2
    assert all(len(one) == 9 and one.isalnum() for one in ids)


def test_problems_are_explained(shop, service):
    service.script = [500]
    _, events = answer(shop, "Hello")
    assert "not available right now" in events[0]["text"]
    service.script = [[]]
    _, events = answer(shop, "Hello")
    assert "empty answer" in events[0]["text"]
    service.cut, service.script = True, [[say("Half an")]]
    _, events = answer(shop, "Hello")
    assert events[-1]["status"] == "failed"


def text_of(events) -> str:
    return "".join(e["text"] for e in events if e["type"] == "text")


def think(text):
    return {"type": "thinking", "thinking": text}


def test_thoughts_are_not_the_answer(shop, service):
    """As NVIDIA's Nemotron does it, and as other services do it."""
    service.script = [
        [think("Secret plan one"), call("describe_tables", tables=["shop.orders"])],
        [think("Secret plan two"), say("Two orders.")],
    ]
    _, events = answer(shop, "How many?")
    assert events[-1]["status"] == "done" and text_of(events).strip() == "Two orders."
    assert "Secret" not in json.dumps(service.requests) + json.dumps(events)
    service.script = [
        [say("<think>\nSecret </think>"), call("describe_tables", tables=["shop.orders"])],
        [say("<think> Secret </think>\n\nTwo <think> orders.")],
    ]
    _, events = answer(shop, "How many?")
    assert text_of(events).strip() == "Two <think> orders."
    service.script, service.reason = [[think("Secret " * 5)]], "length"
    _, events = answer(shop, "How many?")
    assert "to think" in events[0]["text"] and events[-1]["status"] == "failed"


def test_thoughts_in_pieces():
    for text, expected in (
        ("<think>a</think>\n\n b", "b"),
        (" <think>a", ""),
        ("<thin", "<thin"),
        ("a <think>b</think>", "a <think>b</think>"),
        ("", ""),
    ):
        for size in (1, 3, 100):
            thoughts = Thoughts()
            pieces = [text[i : i + size] for i in range(0, len(text), size)]
            assert "".join(map(thoughts.answer_in, pieces)) + thoughts.rest() == expected, (text, size)


def test_waits_for_a_busy_service(shop, service, monkeypatch):
    monkeypatch.setattr(other_models, "WAITS", (0.1, 0.1))
    service.script = [429, 202, [say("Hello.")]]
    _, events = answer(shop, "Hello")
    assert events[-1]["status"] == "done" and len(service.requests) == 3
    service.script = [429, 429, 429]
    _, events = answer(shop, "Hello")
    assert "allows no more questions right now" in events[0]["text"]
    # Nobody waits an hour for an answer.
    service.headers, service.script = {"retry-after": "3600"}, [429]
    _, events = answer(shop, "Hello")
    assert "allows no more questions right now" in events[0]["text"]


def test_files(shop, service):
    add = lambda name, content: shop.post("/api/shifu/files", params={"name": name}, content=content)  # noqa: E731
    picture = b"\x89PNG\r\n\x1a\n..."
    assert "can't read PDF" in add("a.pdf", b"%PDF-1.7").json()["detail"]
    assert "can't see pictures" in add("a.png", picture).json()["detail"]
    text = add("a.py", b"print(1)").json()["id"]
    use(shop, service, key=None, images=True)
    image = add("a.png", picture).json()["id"]
    service.script = [[say("Yes")]]
    answer(shop, "Look", files=[text, image])
    content = service.requests[-1]["messages"][-1]["content"]
    assert [part["type"] for part in content] == ["text", "image_url", "text"]
    assert (
        content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        and "print(1)" in content[0]["text"]
    )


def test_translation_leaves_nothing_that_the_model_cannot_read():
    source = {"type": "base64", "media_type": "application/pdf", "data": "eA=="}
    parts = [
        {"type": "document", "title": "a.pdf", "source": source},
        {"type": "image", "source": source},
        {"type": "text", "text": "Hi"},
    ]
    (message,) = translate([{"role": "user", "content": parts}], images=False)
    assert "a.pdf was here" in message["content"] and "eA==" not in message["content"]


def test_mismatch():
    schema = next(tool for tool in TOOLS if tool["name"] == "propose_presentation")["input_schema"]
    slide = {"title": "a", "text": ["b"], "show": "bar", "sql": ""}
    good = {"title": "a", "subtitle": "", "slides": [slide]}
    assert mismatch(good, schema) is None
    for wrong in (3, {**good, "title": None}, {**good, "slides": [{**slide, "show": "pie"}]}):
        assert mismatch(wrong, schema)
    assert mismatch(True, {"type": "integer"})


def test_only_what_this_question_needs(shop, service):
    """Every request has the rules again, so those that can't matter now are left out."""

    def asked(question, **more):
        service.script = [[say("Fine.")]]
        chat, _ = answer(shop, question, **more)
        body = service.requests[-1]
        return chat, body["messages"], {tool["function"]["name"] for tool in body["tools"]}

    chat, messages, tools = asked("How many orders are there?")
    rules = messages[0]["content"]
    assert not tools & {"find_tables", "use_skill", "propose_presentation", "add_cell"}
    for gone in ("connected databases. You", "<metrics>", "lakedojo::Table", "A <memory> block has"):
        assert gone not in rules
    assert "ask for it with the word PowerPoint" in rules and "Answer in the person's language" in rules
    _, messages, tools = asked("Maak hier een PowerPoint van", chat_id=chat)
    assert "propose_presentation" in tools and "Put the \nname" not in messages[0]["content"]
    # Once a chat is about it, it stays.
    _, messages, tools = asked("Make the title shorter", chat_id=chat)
    assert "propose_presentation" in tools
    # The list of tables only comes with the last question.
    assert ["<workspace>" in m["content"] for m in messages if m["role"] == "user"] == [False, False, True]
    assert "lakedojo::Table" in asked("Write it in Rust")[1][0]["content"]


def test_every_topic_has_its_rule():
    from lakedojo.claude import SYSTEM, TOPICS, shorter

    for start in [start for starts in TOPICS.values() for start in starts]:
        assert SYSTEM.count(f"\n- {start}") == 1, start
    assert shorter(set())[0] == SYSTEM


def test_a_long_chat_becomes_short(shop, service):
    chat = {}
    for turn in range(5):
        wrong = [call("run_sql", title="A", sql=f"SELECT nothing{turn} FROM shop.orders")]
        good = [call("run_sql", title="A", sql=f"SELECT {turn} AS good FROM shop.orders")]
        service.script = [wrong, good, [say(f"Answer {turn}.")]]
        chat = {"chat_id": answer(shop, f"Question {turn}", **chat)[0]}
    first = next(r for r in service.requests[::-1] if r["messages"][-1]["role"] == "user")["messages"]
    text = json.dumps(first[1:])
    assert all(f"Question {turn}" in text for turn in range(5))
    assert all(f"Answer {turn}" in text for turn in range(4))
    # What went wrong before is gone, and of the oldest question only the answer is left.
    assert "nothing" not in text
    assert [f"{turn} AS good" in text for turn in range(4)] == [False, True, True, True]
    roles = [message["role"] for message in first]
    assert not any(a == b == "assistant" for a, b in zip(roles, roles[1:], strict=False))


def test_names_of_skills_are_not_what_a_chat_is_about(shop, service):
    """A new installation has a skill for presentations, and its name goes with each question."""
    slides = {"name": "Create a presentation", "description": "Makes a PowerPoint file", "for_everyone": True}
    shop.post("/api/shifu/skills", json=slides | {"steps": "Make 4 to 8 slides."}).raise_for_status()

    def tools(body):
        return {tool["function"]["name"] for tool in body["tools"]}

    service.script = [[say("Three.")]]
    answer(shop, "How many orders does each product represent, in Rust?")
    body = service.requests[-1]
    assert "Makes a PowerPoint file" in body["messages"][0]["content"]
    assert "use_skill" in tools(body) and "propose_presentation" not in tools(body)
    assert "\n\nPresentations\n" not in body["messages"][0]["content"]
    # When Shifu reads that skill, it has the tool for it from then on.
    service.script = [[call("use_skill", name="create a presentation")], [say("Which year?")]]
    chat, _ = answer(shop, "Something to show to my boss")
    before, after = service.requests[-2:]
    assert "propose_presentation" not in tools(before) and "propose_presentation" in tools(after)
    service.script = [[say("Fine.")]]
    answer(shop, "Last year", chat_id=chat)
    assert "propose_presentation" in tools(service.requests[-1])
    # What stands in the notebook is not the question.
    cell = {"id": "a", "type": "text", "name": "", "source": "Slides for the presentation"}
    service.script = [[say("Fine.")]] * 2
    chat, _ = answer(shop, "Is this right?", notebook={"cells": [cell], "selected": "a"})
    answer(shop, "And now?", chat_id=chat)
    assert "propose_presentation" not in tools(service.requests[-1])
