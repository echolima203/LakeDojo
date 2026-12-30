import json
import time

import pytest

from lakedojo.shifu import language_of

from .fake_claude import KEY, call, say
from .test_catalog import make_schema, make_table

SECRET = b"name,city,amount\nZebulon,Metz,10\nAda,Lyon,x32\n"


def set_up(admin, **changes):
    body = {"api_key": KEY, "model": "claude-opus-5-6", "share_values": False} | changes
    return admin.put("/api/shifu/settings", json=body)


@pytest.fixture
def shop(admin, claude):
    assert set_up(admin).status_code == 204
    make_schema(admin, "shop")
    make_schema(admin, "salaries")
    assert make_table(admin, "shop", "orders", SECRET, description="One row per order").status_code == 201
    assert make_table(admin, "salaries", "pay", SECRET).status_code == 201
    return admin


def ask(client, question, **extra):
    return client.post("/api/shifu/questions", json={"question": question, **extra})


def follow(client, run_id):
    return [json.loads(line) for line in client.get(f"/api/shifu/runs/{run_id}").text.splitlines()]


def answer(client, question, **extra):
    reply = ask(client, question, **extra)
    assert reply.status_code == 202, reply.text
    return reply.json()["chat_id"], follow(client, reply.json()["run_id"])


def tool_results(claude):
    return [
        block
        for block in claude.requests[-1]["messages"][-1]["content"]
        if isinstance(block, dict) and block["type"] == "tool_result"
    ]


def test_settings_are_for_admins_and_hide_the_key(admin, person, claude):
    vi = person("vi", "viewer")
    assert vi.get("/api/shifu/status").json()["ready"] is False
    assert ask(vi, "Hello?").status_code == 409
    assert set_up(vi).status_code == vi.get("/api/shifu/settings").status_code == 403
    assert "not accepted" in set_up(admin, api_key="wrong").json()["detail"]
    assert set_up(admin, api_key=None).status_code == 422
    assert set_up(admin).status_code == 204
    shown = admin.get("/api/shifu/settings")
    assert KEY not in shown.text and shown.json()["key_ends_with"] == "1234"
    # Another setting can change without typing the key again.
    assert set_up(admin, api_key=None, model="claude-haiku-5-5").status_code == 204
    assert vi.get("/api/shifu/status").json() == {
        "ready": True, "model": "Claude Haiku 5.5", "share_values": False, "files": True, "approves": False,
        "sent_to": "Anthropic", "reads": {"pdf": True, "images": True},
    }  # fmt: skip
    admin.delete("/api/shifu/settings/key")
    assert vi.get("/api/shifu/status").json()["ready"] is False


def test_question_becomes_sql_and_values_stay_here(shop, claude):
    claude.script = [
        [say("Let me look."), call("describe_tables", tables=["shop.orders", "shop.nothing"])],
        [call("run_sql", title="Orders per city", sql="SELECT name, city FROM shop.orders ORDER BY name")],
        [say("Here is every customer.")],
    ]
    chat, events = answer(shop, "Who are our customers?")
    assert [e["type"] for e in events if e["type"] != "text"] == ["looked", "sql", "result", "end"]
    result = next(e for e in events if e["type"] == "result")
    assert result["rows"] == [["Ada", "Lyon"], ["Zebulon", "Metz"]]
    assert events[-1]["status"] == "done"

    sent = json.dumps(claude.requests)
    assert "shop.orders: One row per order" in sent and "amount (text)" in sent
    assert "Zebulon" not in sent and "Metz" not in sent
    assert "The values are hidden from you" in tool_results(claude)[0]["content"]

    # The answer is still there later, and Claude is reminded of it in the next question.
    saved = shop.get(f"/api/shifu/chats/{chat}").json()
    assert saved["title"] == "Who are our customers?" and saved["running"] is None
    assert [e["type"] for e in saved["questions"][0]["events"]] == ["text", "looked", "sql", "result", "text"]
    claude.script = [[say("You're welcome.")]]
    answer(shop, "Thanks", chat_id=chat)
    roles = [message["role"] for message in claude.requests[-1]["messages"]]
    assert roles == ["user", "assistant", "user", "assistant", "user", "assistant", "user"]
    used = shop.get("/api/shifu/settings").json()["this_month"]
    # Four requests, each with 100 tokens read and 20 written.
    assert used == {"questions": 2, "cost": pytest.approx(4 * (100 * 4 + 20 * 20) / 1e6)}


def test_values_are_shared_only_when_turned_on(shop, claude):
    set_up(shop, share_values=True)
    claude.script = [[call("run_sql", title="All", sql="SELECT * FROM shop.orders")], [say("Two orders.")]]
    chat, _ = answer(shop, "Show the orders")
    assert "Zebulon" in tool_results(claude)[0]["content"]
    # Turning it off also holds for what earlier answers contain.
    set_up(shop, share_values=False)
    reply = ask(shop, "And now?", chat_id=chat)
    assert reply.status_code == 409 and "Start a new chat" in reply.json()["detail"]


def test_errors_do_not_leak_values(shop, claude):
    bad = "SELECT CAST(amount AS INTEGER) FROM shop.orders"
    claude.script = [[call("run_sql", title="Sum", sql=bad)], [say("Some amounts are not numbers.")]]
    _, events = answer(shop, "Total amount?")
    assert "x32" in next(e for e in events if e["type"] == "result")["error"]
    assert "x32" not in json.dumps(claude.requests)
    assert tool_results(claude)[0]["is_error"] is True


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE shop.orders",
        "DELETE FROM shop.orders",
        "UPDATE shop.orders SET city = 'Paris'",
        "INSERT INTO shop.orders SELECT * FROM shop.orders",
        "CREATE TABLE shop.copy AS SELECT * FROM shop.orders",
        "SELECT 1; DROP TABLE shop.orders",
        "SELECT * FROM read_csv('/etc/passwd')",
    ],
)
def test_shifu_can_only_read(shop, claude, sql):
    claude.script = [[call("run_sql", title="Change", sql=sql)], [say("I can't.")]]
    _, events = answer(shop, "Do it")
    assert tool_results(claude)[0]["is_error"] is True
    assert not [e for e in events if e["type"] in ("sql", "result")]
    assert shop.get("/api/schemas/shop/tables/orders").json()["row_count"] == 2
    assert [t["name"] for t in shop.get("/api/schemas/shop").json()["tables"]] == ["orders"]


def test_only_chosen_tables_and_own_rights(shop, person, claude):
    steal = [
        [call("describe_tables", tables=["salaries.pay"])],
        [call("run_sql", title="Pay", sql="SELECT * FROM salaries.pay")],
        [say("No.")],
    ]
    # Ada can read both, but chose one for this chat.
    claude.script = [list(step) for step in steal]
    _, events = answer(shop, "Salaries?", tables=[["shop", "orders"]])
    assert [e["type"] for e in events if e["type"] != "text"] == ["end"]
    assert "salaries" not in claude.requests[0]["messages"][0]["content"]

    # Vi can read one schema only.
    vi = person("vi", "viewer")
    shop.put("/api/schemas/shop/access", json={"everyone": "read", "people": []})
    claude.script = [list(step) for step in steal]
    _, events = answer(vi, "Salaries?", tables=[["salaries", "pay"], ["shop", "orders"]])
    assert [e["type"] for e in events if e["type"] != "text"] == ["end"]
    assert "salaries.pay" not in claude.requests[-3]["messages"][0]["content"]
    assert "shop.orders" in claude.requests[-3]["messages"][0]["content"]


def test_chats_are_private(shop, person, claude):
    claude.script = [[say("Hi.")]]
    reply = ask(shop, "Hello").json()
    follow(shop, reply["run_id"])
    other = person("eve", "admin")
    assert other.get("/api/shifu/chats").json() == []
    assert other.get(f"/api/shifu/chats/{reply['chat_id']}").status_code == 404
    assert other.get(f"/api/shifu/runs/{reply['run_id']}").status_code == 404
    assert other.post(f"/api/shifu/runs/{reply['run_id']}/stop").status_code == 404
    assert other.delete(f"/api/shifu/chats/{reply['chat_id']}").status_code == 404
    assert ask(other, "More", chat_id=reply["chat_id"]).status_code == 404
    assert shop.delete(f"/api/shifu/chats/{reply['chat_id']}").status_code == 204
    assert shop.get("/api/shifu/chats").json() == []


def test_stop_and_go_on(shop, claude):
    claude.pause = 0.05
    claude.script = [[say("word " * 400)]]
    reply = ask(shop, "Tell me everything").json()
    assert ask(shop, "Another").status_code == 409
    assert shop.get(f"/api/shifu/chats/{reply['chat_id']}").json()["running"] == reply["run_id"]
    time.sleep(0.5)
    assert shop.post(f"/api/shifu/runs/{reply['run_id']}/stop").status_code == 204
    events = follow(shop, reply["run_id"])
    assert events[-1]["status"] == "stopped" and 1 < len(events) < 100
    claude.pause = 0
    claude.script = [[say("Sure.")]]
    _, events = answer(shop, "Shorter please", chat_id=reply["chat_id"])
    assert events[-1]["status"] == "done"
    assert "not finished" in json.dumps(claude.requests[-1]["messages"])


@pytest.mark.parametrize(
    "step, message", [(401, "not accepted"), (404, "chosen model"), (400, "log"), ("refusal", "declined")]
)
def test_problems_are_explained(shop, claude, step, message):
    claude.script = [step]
    _, events = answer(shop, "Hello")
    assert events[-1]["status"] == "failed" and message in events[-2]["text"]


def test_code_from_an_editor(shop, claude):
    claude.script = [[say("Use this:\n```sql\nSELECT 1\n```")]]
    code = {"language": "sql", "source": "SELEC 1", "error": "syntax error"}
    chat, _ = answer(shop, "Fix this", code=code)
    asked = claude.requests[0]["messages"][0]["content"]
    assert '<code language="sql">\nSELEC 1\n</code>' in asked and "syntax error" in asked
    assert shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["code"]["source"] == "SELEC 1"


def test_thoughts_are_kept_only_while_answering(shop, claude):
    thought = {"type": "thinking", "thinking": "", "signature": "abc"}
    look = call("describe_tables", tables=["shop.orders"])
    claude.script = [[thought, look], [thought, say("Done.")], [say("Bye.")]]
    chat, _ = answer(shop, "One")
    assert [b["type"] for b in claude.requests[1]["messages"][1]["content"]] == ["thinking", "tool_use"]
    answer(shop, "Two", chat_id=chat)
    assert "signature" not in json.dumps(claude.requests[2]["messages"])


def cells(*sources, **extra):
    made = [{"id": f"c{i}", "type": "sql", "source": s, "name": f"df{i}"} for i, s in enumerate(sources, 1)]
    return {"cells": made, **extra}


def proposals(events):
    return [event for event in events if event["type"] == "cell"]


def test_whole_notebook_is_asked_about(shop, claude):
    notebook = cells("SELECT 1 AS one", "SELECT nme FROM shop.orders", selected="c2")
    notebook["cells"][1]["error"] = "nme not found"
    claude.script = [[say("Cell 2 has a typo.")], [say("Bye.")]]
    chat, _ = answer(shop, "What is wrong?", notebook=notebook)
    asked = claude.requests[0]["messages"][0]["content"]
    assert '<cell number="1" type="sql" result_name="df1">\nSELECT 1 AS one\n</cell>' in asked
    assert "nme not found" in asked and "has selected cell 2" in asked
    saved = shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]
    assert saved["code"] == {"cells": 2, "selected": 2}
    # Only the last question carries the notebook, so a long chat stays affordable.
    answer(shop, "Thanks", chat_id=chat, notebook=cells("SELECT 2 AS two"))
    sent = json.dumps(claude.requests[1]["messages"])
    assert "AS one" not in sent and "AS two" in sent and "What is wrong?" in sent


def test_cells_are_only_proposed(shop, claude):
    claude.script = [
        [
            call("change_cell", cell=2, source="SELECT name FROM shop.orders"),
            call("add_cell", cell=1, type="python", result_name="", source="df1.plot()"),
            call("add_cell", cell=1, type="text", result_name="", source="# Then this"),
            call("add_cell", cell=0, type="sql", result_name="fresh", source="DROP TABLE shop.orders"),
        ],
        [say("Four proposals.")],
    ]
    chat, events = answer(shop, "Go", notebook=cells("SELECT 1", "SELECT nme"))
    changed, plot, text, top = proposals(events)
    assert (changed["cell"], changed["after"], changed["language"]) == ("c2", None, "sql")
    assert plot["after"] == ["c1"] and text["after"] == [plot["cell"], "c1"] and top["after"] == []
    assert not any(block["is_error"] for block in tool_results(claude))
    # Nothing ran, and the proposals are still there later.
    assert shop.get("/api/schemas/shop/tables/orders").json()["row_count"] == 2
    assert proposals(shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["events"]) == proposals(
        events
    )


@pytest.mark.parametrize(
    "proposal",
    [
        call("change_cell", cell=0, source="x"),
        call("change_cell", cell=2, source="x"),
        call("add_cell", cell=-1, type="python", result_name="", source="x"),
        call("add_cell", cell=1, type="sql", result_name="df1", source="SELECT 1"),
        call("add_cell", cell=1, type="sql", result_name="", source="SELECT 1"),
        call("add_cell", cell=1, type="sql", result_name="my name", source="SELECT 1"),
    ],
)
def test_wrong_proposals_are_refused(shop, claude, proposal):
    claude.script = [[proposal], [say("Sorry.")]]
    _, events = answer(shop, "Go", notebook=cells("SELECT 1"))
    assert tool_results(claude)[0]["is_error"] is True and not proposals(events)


def test_an_answer_goes_on_without_the_page(shop, person, claude):
    claude.script = [
        [say("One moment.")],
    ]
    claude.pause = 0.2
    asked = ask(shop, "Go").json()
    status = f"/api/shifu/questions/{asked['question_id']}"
    assert shop.get(status).json() == {"running": True}
    assert person("vi", "viewer").get(status).json() == {"running": False}
    # Nobody follows the answer.
    for _ in range(100):
        if not shop.get(status).json()["running"]:
            break
        time.sleep(0.1)
    saved = shop.get(f"/api/shifu/chats/{asked['chat_id']}").json()["questions"][0]
    assert (saved["status"], saved["events"][0]["text"].strip()) == ("done", "One moment.")


def test_a_change_can_give_a_cell_another_type(shop, claude):
    chart = {"type": "map", "x": "name", "y": ["n"], "split": "", "lat": "", "lon": ""}
    query = "SELECT name, count(*) AS n FROM shop.orders GROUP BY name"
    notebook = cells("SELECT 1", query)
    notebook["cells"][1] |= {"type": "python", "name": "", "error": "IndentationError"}
    claude.script = [
        [
            call("change_cell", cell=2, type="sql", source=query, chart=chart),
            # Smaller models forget the type, or give the old one.
            call("change_cell", cell=2, source=query),
            call("change_cell", cell=2, type="python", source=query),
            call("add_cell", cell=2, type="python", result_name="", source=query),
            call("change_cell", cell=1, type="sql", source="import os\nos.getcwd()"),
        ],
        [say("Done.")],
    ]
    _, events = answer(shop, "Show a map", notebook=notebook)
    first, *others, back = proposals(events)
    assert (first["cell"], first["language"], first["was"], first["name"]) == ("c2", "sql", "python", "df")
    assert first["chart"]["type"] == "map"
    assert {p["language"] for p in others} == {"sql"} and all(p["name"] for p in others)
    assert (back["language"], back["name"]) == ("python", "")


@pytest.mark.parametrize(
    ("said", "source", "language"),
    [
        ("python", "%pip install x\nimport x", "python"),
        ("python", "SELECT a,, b FROM t", "sql"),
        ("python", "print(", "python"),
        ("sql", "SELECT a,, b FROM t", "sql"),
        ("sql", "df.plot()", "python"),
        ("python", "x = 1", "python"),
        ("text", "SELECT 1", "text"),
        ("rust", "let a = 1;", "rust"),
    ],
)
def test_code_gets_a_cell_of_its_own_language(said, source, language):
    assert language_of(source, said) == language


def test_does_not_go_in_circles(shop, claude):
    same = cells("SELECT nme FROM shop.orders")
    query = "SELECT CAST(name AS DATE) FROM shop.orders"  # only fails when it runs
    claude.script = [
        [call("change_cell", cell=1, type="sql", source=query)],
        [say("!")],
    ]
    chat, events = answer(shop, "Fix it", notebook=same)
    assert "didn't help" not in json.dumps(claude.requests[-1]["messages"])
    failed = cells(query)
    failed["cells"][0]["error"] = "Could not convert"
    claude.script = [
        [call("change_cell", cell=1, type="sql", source=query)],
        [say("!")],
    ]
    _, events = answer(shop, "Fix it", chat_id=chat, notebook=failed)
    assert "didn't help" in json.dumps(claude.requests[-1]["messages"])
    assert not proposals(events) and "already exactly like this" in tool_results(claude)[0]["content"]


def test_python_can_not_read_tables(shop, claude):
    source = "import duckdb\nduckdb.connect().sql('SELECT * FROM shop.orders').df()"
    claude.script = [
        [
            call("add_cell", cell=1, type="python", result_name="", source=source),
            call(
                "add_cell",
                cell=1,
                type="python",
                result_name="",
                source="import duckdb\nduckdb.sql('FROM df')",
            ),
        ],
        [say("Done.")],
    ]
    _, events = answer(shop, "Plot it", notebook=cells("SELECT 1"))
    assert "Python has no access" in tool_results(claude)[0]["content"] and len(proposals(events)) == 1


def test_no_proposals_without_a_notebook(shop, claude):
    claude.script = [[call("change_cell", cell=1, source="x")], [say("Sorry.")]]
    _, events = answer(shop, "Go")
    assert "No notebook" in tool_results(claude)[0]["content"] and not proposals(events)


def test_very_long_notebook_is_cut(shop, claude):
    claude.script = [[call("change_cell", cell=1, source="x")], [say("Sorry.")]]
    long = cells("a" * 90_000, "b" * 90_000, "SELECT 3", selected="c3")
    answer(shop, "Go", notebook=long)
    asked = claude.requests[0]["messages"][0]["content"]
    assert "bbb" in asked and "aaa" not in asked and "Left out" in asked
    assert "not seen this cell" in tool_results(claude)[0]["content"]


def test_knows_the_open_page(shop, person, claude):
    def asked(client, page):
        claude.script = [[say("I see.")]]
        chat, _ = answer(client, "What is this?", page=page)
        about = client.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["code"]
        return claude.requests[-1]["messages"][-1]["content"], about

    text, about = asked(shop, "/catalog/shop/tables/orders")
    assert about == {"page": "the table shop.orders"}
    assert "Description: One row per order\nColumns:\n  name (text)" in text and "Zebulon" not in text
    text, about = asked(shop, "/jobs")
    assert about == {"page": "the list of jobs"} and "<page>" not in text
    for nowhere in (
        "",
        "/nothing",
        "/jobs/99999",
        "/catalog/shop/tables/none",
        "/dashboards/1x",
        "/catalog/%00",
    ):
        text, about = asked(shop, nowhere)
        assert about is None and "page open" not in text

    board = {
        "widgets": [{"id": "a", "type": "bar", "title": "By city", "sql": "SELECT city FROM shop.orders"}],
        "filters": [{"name": "period", "label": "When", "type": "dates"}],
    }
    item = {"kind": "dashboard", "name": "Sales", "content": json.dumps(board)}
    board_id = shop.post("/api/items", json=item).json()["id"]
    text, about = asked(shop, f"/dashboards/{board_id}")
    assert "By city\nSELECT city FROM shop.orders" in text and "$period_from" in text
    # Someone else's dashboard, and a schema that is not shared.
    vi = person("vi", "viewer")
    for page in (f"/dashboards/{board_id}", "/catalog/salaries", "/catalog/salaries/tables/pay"):
        text, about = asked(vi, page)
        assert about is None and "By city" not in text and "amount" not in text


def test_knows_why_a_job_failed(shop, person, claude):
    bad = {"kind": "query", "name": "Bad", "content": "SELECT nothing FROM shop.orders"}
    step = shop.post("/api/items", json=bad).json()["id"]
    job = {"name": "Every night", "steps": [step], "schedule": None, "zone": "UTC"}
    job_id = shop.post("/api/jobs", json=job).json()["id"]
    shop.post(f"/api/jobs/{job_id}/runs")
    for _ in range(100):
        run = shop.get(f"/api/jobs/{job_id}/runs").json()[0]
        if run["status"] == "failed":
            break
        time.sleep(0.1)
    claude.script = [[say("A column is missing.")], [say("Indeed.")]]
    chat, _ = answer(shop, "Why?", page=f"/jobs/{job_id}/runs/{run['id']}")
    text = claude.requests[-1]["messages"][-1]["content"]
    assert "a run of the job Every night" in text and "SELECT nothing FROM shop.orders" in text
    assert '"nothing"' in text.split("<error>")[1]
    # Later only the page itself is remembered, not what it showed then.
    answer(shop, "And now?", chat_id=chat, page=f"/jobs/{job_id}")
    before, now = (claude.requests[-1]["messages"][i]["content"] for i in (0, -1))
    assert "Every night" in before and "SELECT nothing" not in before
    assert "Step 1: Bad" in now and "failed" in now
    claude.script = [[say("Which job?")]]
    answer(person("ed", "editor"), "Why?", page=f"/jobs/{job_id}")
    assert "Every night" not in claude.requests[-1]["messages"][-1]["content"]


def test_what_claude_can_read_from_its_cache(admin, claude):
    set_up(admin)
    claude.script = [[say("One.")], [say("Two.")]]
    chat, _ = answer(admin, "First")
    answer(admin, "Second", chat_id=chat)
    first, second = claude.requests
    assert all(part["cache_control"] for part in first["system"])
    assert first["system"] == second["system"] and first["tools"] == second["tools"]
    *_, before, now = second["messages"]
    assert before["content"][-1]["cache_control"] and "cache_control" not in json.dumps(now)
