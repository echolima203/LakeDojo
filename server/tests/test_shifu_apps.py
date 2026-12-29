import json

import pytest

from .fake_claude import call, say
from .test_shifu import answer, shop, tool_results  # noqa: F401

FILES = [
    {"name": "app.py", "text": "import streamlit as st\nst.title('Old')\n"},
    {"name": "notes.txt", "text": "hello"},
]


def of(events) -> list[dict]:
    return [event for event in events if event["type"] == "app"]


def test_changes_to_an_open_app_are_proposed(shop, claude):  # noqa: F811
    new = "import streamlit as st\nst.title('New')\n"
    claude.script = [
        [call("propose_app", name="", files=[{"name": "app.py", "text": new}, FILES[1]])],
        [say("Look at it.")],
    ]
    item = shop.post(
        "/api/items", json={"kind": "app", "name": "Sales", "content": json.dumps({"files": FILES})}
    ).json()
    app = {"files": FILES, "open": "notes.txt", "error": "NameError: x"}
    chat, events = answer(shop, "Change the title", app=app, page=f"/apps/{item['id']}/edit")
    [proposal] = of(events)
    # Files that stay the same are left out.
    assert proposal["files"] == [{"name": "app.py", "text": new}] and proposal["name"] == ""
    asked = claude.requests[0]["messages"][0]["content"]
    for part in ("st.title('Old')", "NameError: x", "looks at notes.txt", "the app Sales"):
        assert part in asked
    saved = shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]
    assert of(saved["events"]) == [proposal] and saved["code"] == {"page": "the app Sales"}
    # Nothing changed, and the files are only told once.
    assert shop.get(f"/api/items/{item['id']}").json()["version"] == 1
    claude.script = [[say("Yes")]]
    answer(shop, "Sure?", chat_id=chat)
    assert "NameError: x" not in json.dumps(claude.requests[-1]["messages"])


def test_a_new_app_from_any_page(shop, claude):  # noqa: F811
    claude.script = [
        [call("propose_app", name=" Sales  page ", files=[{"name": "index.html", "text": "<h1>Hi</h1>"}])],
        [say("Made.")],
    ]
    [proposal] = of(answer(shop, "Make an app", page="/apps")[1])
    assert proposal["name"] == "Sales page"


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ([{"name": "app.py", "text": "def x(:"}], "not valid Python"),
        ([{"name": "a/app.py", "text": ""}], "without folders"),
        ([{"name": "page.css", "text": "a {}"}], "needs a file app.py"),
        ([{"name": "index.html", "text": "<script>fetch('/notes')</script>"}], "can't start with /"),
        ([{"name": "index.html", "text": '<script src="https://cdn.x/a.js">'}], "from the internet"),
    ],
)
def test_what_can_not_work_is_refused(shop, claude, files, why):  # noqa: F811
    claude.script = [[call("propose_app", name="x", files=files)], [say("Sorry")]]
    assert of(answer(shop, "Make an app")[1]) == []
    assert why in json.dumps(tool_results(claude))


def test_the_page_of_an_app(shop, person, claude):  # noqa: F811
    content = json.dumps({"files": FILES})
    item = shop.post("/api/items", json={"kind": "app", "name": "Sales", "content": content}).json()
    claude.script = [[say("Yes")]]
    answer(shop, "What is this?", page=f"/apps/{item['id']}")
    assert "st.title('Old')" in json.dumps(claude.requests[-1]["messages"])
    other = person("eve", "editor")
    claude.script = [[say("No")]]
    answer(other, "What is this?", page=f"/apps/{item['id']}")
    assert "Old" not in json.dumps(claude.requests[-1]["messages"])
