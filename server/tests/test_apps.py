import json
import sqlite3
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql

pytestmark = pytest.mark.usefixtures("app_service")

PAGE = "<h1>Notes</h1><script src='page.js'></script>"
PROGRAM = """
import lakedojo
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, RedirectResponse

app = FastAPI()
print("Hello from the start")
notes = lakedojo.database()
notes.execute("CREATE TABLE IF NOT EXISTS notes (text, person)")


@app.get("/orders")
def orders(country: str | None = None):
    try:
        frame = lakedojo.sql("SELECT * FROM sales.orders WHERE $c IS NULL OR country = $c ", c=country)
    except lakedojo.SqlError as problem:
        return {"problem": str(problem)}
    return {"rows": frame.to_dict("records"), "types": [str(t) for t in frame.dtypes]}


@app.post("/sql")
async def any_sql(request: Request):
    try:
        return len(lakedojo.sql((await request.body()).decode()))
    except lakedojo.SqlError as problem:
        return str(problem)


@app.post("/notes")
async def add(request: Request):
    who = lakedojo.person(request)
    notes.execute("INSERT INTO notes VALUES (?, ?)", [(await request.json())["text"], who.name])
    return who


@app.get("/notes")
def read():
    return [dict(row) for row in notes.execute("SELECT * FROM notes")]


@app.get("/seen/{rest:path}")
def seen(request: Request, rest: str):
    reply = JSONResponse({"headers": dict(request.headers), "query": str(request.url.query), "rest": rest})
    reply.set_cookie("lakedojo_session", "stolen")
    reply.headers["Content-Security-Policy"] = "none"
    return reply


@app.get("/away")
def away():
    return RedirectResponse("/notes")


@app.websocket("/echo")
async def echo(socket: WebSocket):
    await socket.accept(socket.scope["subprotocols"][0] if socket.scope["subprotocols"] else None)
    seen = socket.headers
    await socket.send_json({"person": seen["x-forwarded-email"], "cookie": seen.get("cookie")})
    while True:
        await socket.send_bytes(b"got " + (await socket.receive_text()).encode())
"""


def files(**texts) -> str:
    return json.dumps({"files": [{"name": k.replace("__", "."), "text": v} for k, v in texts.items()]})


OWN_PAGE = files(app__py=PROGRAM, index__html=PAGE, page__js="1", requirements__txt="# nothing")


def new_app(client, content=OWN_PAGE, name="Notes") -> dict:
    reply = client.post("/api/items", json={"kind": "app", "name": name, "content": content})
    assert reply.status_code == 201, reply.text
    return reply.json()


def deploy(client, item, good=True):
    reply = client.post(f"/api/apps/{item['id']}/deploy", json={"version": item["version"]})
    assert reply.is_success == good, reply.text
    return reply.json()


def opened(client, item) -> str:
    reply = client.post(f"/api/apps/{item['id']}/open")
    assert reply.status_code == 200, reply.text
    return reply.json()["address"]


def share(client, item, level="read", who="everyone"):
    client.put(f"/api/items/{item['id']}/access", json={"everyone": level, "people": []}).raise_for_status()


@pytest.fixture
def notes(admin):
    make_schema(admin, "sales")
    sql(admin, "CREATE TABLE sales.orders AS FROM (VALUES (1, 'France'), (2, 'Belgium')) t(id, country)")
    item = new_app(admin)
    deploy(admin, item)
    return item


def test_page_and_program(admin, notes):
    address = opened(admin, notes)
    page = admin.get(address)
    assert (page.text, page.headers["content-type"]) == (PAGE, "text/html; charset=utf-8")
    assert admin.get(f"{address}page.js").text == "1"
    for hidden in ("app.py", "requirements.txt", "..%2fapp.py", "none.js", "..%2f..%2fpackages.json"):
        assert admin.get(address + hidden).status_code == 404, hidden
    assert admin.get(f"{address}orders").json() == {
        "rows": [{"id": 1, "country": "France"}, {"id": 2, "country": "Belgium"}],
        "types": ["int32", "str"],
    }
    assert admin.get(f"{address}orders", params={"country": "Belgium"}).json()["rows"] == [
        {"id": 2, "country": "Belgium"}
    ]
    assert admin.get(f"{address}orders", params={"country": "x' OR '1'='1"}).json()["rows"] == []
    assert admin.get(f"{address}away").json() == []
    assert admin.get(address.rstrip("/"), follow_redirects=False).headers["location"] == address
    assert admin.get("/api/runs").json()[0]["sql"].startswith("CREATE TABLE")  # not those of the app


def test_the_page_is_kept_apart(admin, notes):
    address = opened(admin, notes)
    reply = admin.get(
        f"{address}seen/a%2Fb?x=1%202&y", headers={"Authorization": "Bearer x", "X-Forwarded-Email": "me"}
    )
    seen = reply.json()
    assert (seen["query"], seen["rest"]) == ("x=1%202&y", "a/b")
    assert "cookie" not in seen["headers"] and "authorization" not in seen["headers"]
    assert seen["headers"]["x-forwarded-email"] == "ada@example.com"
    assert "set-cookie" not in reply.headers
    policy = reply.headers["content-security-policy"]
    assert policy.startswith("sandbox allow-scripts") and "same-origin" not in policy
    assert "frame-ancestors 'self'" in policy
    # Its own page is another site for the browser, and has to be able to ask things here.
    asked = admin.post(f"{address}notes", json={"text": "hi"}, headers={"Origin": "null"})
    assert asked.json() == {"name": "Ada", "email": "ada@example.com"}
    assert asked.headers["access-control-allow-origin"] == "null"
    before = admin.options(
        f"{address}notes",
        headers={
            "Origin": "null",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert before.headers["access-control-allow-headers"] == "content-type"
    # But not in LakeDojo itself.
    assert admin.post("/api/folders", json={"name": "x"}, headers={"Origin": "null"}).status_code == 403


def test_live_connection(admin, notes):
    address = opened(admin, notes)
    with admin.websocket_connect(f"{address}echo", subprotocols=["one", "two"]) as page:
        assert page.accepted_subprotocol == "one"
        assert page.receive_json() == {"person": "ada@example.com", "cookie": None}
        page.send_text("é")
        assert page.receive_bytes() == "got é".encode()
        assert app.state.apps.tickets.connected[notes["id"]] == 1
    with pytest.raises(WebSocketDisconnect), admin.websocket_connect("/app/wrong/echo"):
        pass


def test_who_can_open(admin, notes, person, monkeypatch):
    monkeypatch.setattr("lakedojo.app_proxy.CHECK_SECONDS", 0)
    viewer, editor = person("vic", "viewer"), person("eve", "editor")
    assert viewer.post(f"/api/apps/{notes['id']}/open").status_code == 404
    assert viewer.get("/api/apps").json() == []
    share(admin, notes)
    assert [one["item_id"] for one in viewer.get("/api/apps").json()] == [notes["id"]]
    address = opened(viewer, notes)
    # With the rights of the person who deployed it.
    assert len(viewer.get(f"{address}orders").json()["rows"]) == 2
    assert viewer.post(f"{address}notes", json={"text": "mine"}).json()["name"] == "Vic"
    for client in (viewer, editor):
        assert client.post(f"/api/apps/{notes['id']}/deploy", json={"version": 1}).status_code == 403
        assert client.get(f"/api/apps/{notes['id']}/log").status_code == 403
        assert client.delete(f"/api/apps/{notes['id']}/deployment").status_code == 403
    client = editor
    his = opened(client, notes)
    client.post("/api/logout").raise_for_status()
    assert client.get(his).status_code == 403
    admin.put(f"/api/items/{notes['id']}/access", json={"everyone": None, "people": []})
    assert viewer.get(address).status_code == 403
    assert admin.get("/app/nothing/").status_code == 403


def test_reads_with_the_rights_of_the_deployer(admin, notes, person):
    editor = person("eve", "editor")
    share(admin, notes, "write")
    deploy(editor, notes)
    address = opened(admin, notes)
    assert "you don't have access" in admin.get(f"{address}orders").json()["problem"]
    admin.patch(f"/api/users/{editor.user_id}", json={"active": False}).raise_for_status()
    assert "switched off" in admin.get(f"{address}orders").json()["problem"]


def test_only_reads(admin, notes):
    address = opened(admin, notes)

    def ask(text):
        return admin.post(f"{address}sql", content=text).json()

    assert ask("SELECT 1 AS n UNION ALL SELECT 2") == 2
    for text in (
        "DELETE FROM sales.orders",
        "DROP TABLE sales.orders",
        "CREATE TABLE sales.x AS SELECT 1 AS n",
    ):
        assert "Apps can only read" in ask(text)
    assert "no schema" in ask("FROM nothing.here") or "schema" in ask("FROM nothing.here")
    assert ask("SELECT * FROM range(1200000) t(n)") == 1_000_000
    assert ask("SELECT x") != ""


def test_a_key_is_needed(admin, notes):
    from lakedojo.app_tables import key_for
    from lakedojo.lake import LakeError

    tables, right = app.state.apps.tables, key_for(app.state, notes["id"], 1)
    assert tables.read(right, "SELECT 1 AS n", {}).num_rows == 1
    for wrong in ("", "1.1.x", right[:-1], right.replace(".1.", ".2."), "x.y.z"):
        with pytest.raises(LakeError, match="started again"):
            tables.read(wrong, "SELECT 1 AS n", {})
    deploy(admin, notes)
    with pytest.raises(LakeError, match="deployed again"):
        tables.read(right, "SELECT 1 AS n", {})


def test_new_versions(admin, notes):
    address = opened(admin, notes)
    admin.post(f"{address}notes", json={"text": "stays"})
    changed = files(app__py=PROGRAM.replace("Hello", "Good day"), index__html="Second")
    item = admin.patch(f"/api/items/{notes['id']}", json={"version": 1, "content": changed}).json()
    assert admin.get(f"/api/apps/{item['id']}").json()["deployed"]["changed"]
    assert admin.get(address).text == PAGE
    assert admin.post(f"/api/apps/{item['id']}/deploy", json={"version": 1}).status_code == 409
    found = deploy(admin, item)["deployed"]
    assert (found["number"], found["changed"], found["deployed_by"]) == (2, False, "Ada")
    assert admin.get(address).text == "Second"
    assert [note["text"] for note in admin.get(f"{address}notes").json()] == ["stays"]
    assert "Good day" in admin.get(f"/api/apps/{item['id']}/log").json()["text"]
    # One with a mistake doesn't replace what works.
    broken = files(app__py="import nothing_like_this")
    item = admin.patch(f"/api/items/{notes['id']}", json={"version": 2, "content": broken}).json()
    problem = deploy(admin, item, good=False)["detail"]
    assert "No module named 'nothing_like_this'" in problem and "version from before" in problem
    assert admin.get(address).text == "Second"
    assert len(admin.get(f"{address}orders").json()["rows"]) == 2
    assert admin.get(f"/api/apps/{item['id']}").json()["deployed"]["changed"]


def test_starts_when_it_is_needed(admin, notes):
    address = opened(admin, notes)
    app.state.app_box.stop(notes["id"])
    assert admin.get(f"/api/apps/{notes['id']}/log").json()["running"] is False
    assert admin.get(address).text == PAGE
    assert admin.get(f"/api/apps/{notes['id']}/log").json()["running"] is True


def test_stops_when_nobody_uses_it(admin, notes, monkeypatch):
    monkeypatch.setattr("lakedojo.apps.IDLE_MINUTES", 0.005)
    apps = app.state.apps
    from threading import Thread

    address = opened(admin, notes)
    with admin.websocket_connect(f"{address}echo") as page:
        page.receive_json()
        Thread(target=apps._stop_idle, daemon=True).start()
        time.sleep(1.2)
        assert notes["id"] in apps.box.about()["running"]
    time.sleep(1.5)
    assert notes["id"] not in apps.box.about()["running"]


def test_mistakes(admin):
    for content, problem in (
        (files(), "app.py"),
        (files(app__py="x = 1"), "FastAPI app with the name app"),
        (files(app__py="import time; time.sleep(0.2); 1 / 0"), "ZeroDivisionError"),
        (files(index__html="x", requirements__txt="git+https://example.com/x"), "requirements.txt, line 1"),
        (files(index__html="x", requirements__txt="\nno-such-package-lakedojo-1"), "no-such-package"),
    ):
        item = new_app(admin, content)
        assert problem in deploy(admin, item, good=False)["detail"]
        assert admin.get(f"/api/apps/{item['id']}").json() == {"deployed": None}
        assert admin.post(f"/api/apps/{item['id']}/open").status_code == 409
    for wrong in (
        '{"files": [{"name": "../x", "text": ""}]}',
        '{"files": [{"name": ".x", "text": ""}]}',
        files(**{"a.py": "", "A.py": ""}),
        "[]",
    ):
        reply = admin.post("/api/items", json={"kind": "app", "name": "x", "content": wrong})
        assert reply.status_code == 422, wrong


def test_only_a_page(admin):
    item = new_app(admin, files(index__html="Only this"))
    deploy(admin, item)
    assert admin.get(opened(admin, item)).text == "Only this"


def test_packages(admin):
    program = "from fastapi import FastAPI\nimport humanize\napp = FastAPI()\n"
    program += "@app.get('/')\ndef home(): return humanize.intcomma(1234567), humanize.__file__"
    item = new_app(admin, files(app__py=program, requirements__txt="humanize==4.12.0  # numbers"))
    admin.put("/api/packages/settings", json={"allow": "none"})
    assert "turned off" in deploy(admin, item, good=False)["detail"]
    admin.put("/api/packages/settings", json={"allow": "all"})
    deploy(admin, item)
    address = opened(admin, item)
    text, where = admin.get(address).json()
    assert text == "1,234,567" and f"/{item['id']}/packages/" in where
    # The unpacked ones are lost, for example after a restore on another computer.
    app.state.app_box.remove(item["id"])
    assert admin.get(address).json()[0] == "1,234,567"


def test_streamlit(admin, notes):
    program = "import streamlit as st\nimport lakedojo\nst.title('Hello ' + lakedojo.person().name)\n"
    program += "st.write(len(lakedojo.sql('FROM sales.orders')))"
    item = new_app(admin, files(app__py=program))
    deploy(admin, item)
    address = opened(admin, item)
    assert "<title>Streamlit</title>" in admin.get(address).text
    assert admin.get(f"{address}_stcore/health").text == "ok"
    with admin.websocket_connect(f"{address}_stcore/stream", subprotocols=["streamlit"]) as page:
        from streamlit.proto.BackMsg_pb2 import BackMsg

        ask = BackMsg()
        ask.rerun_script.query_string = ""
        page.send_bytes(ask.SerializeToString())
        got = b""
        while b"script_finished" not in got and b"Hello Ada" not in got:
            got += page.receive_bytes()
        assert b"Hello Ada" in got


def test_take_offline_and_delete(admin, notes):
    address = opened(admin, notes)
    admin.post(f"{address}notes", json={"text": "stays"})
    admin.delete(f"/api/apps/{notes['id']}/deployment").raise_for_status()
    assert admin.get(address).status_code == 403
    assert admin.post(f"/api/apps/{notes['id']}/open").status_code == 409
    deploy(admin, notes)
    assert [note["text"] for note in admin.get(f"{opened(admin, notes)}notes").json()] == ["stays"]
    admin.delete(f"/api/items/{notes['id']}").raise_for_status()
    # What it keeps can come back with it from the trash.
    assert admin.get(address).status_code in (403, 404)
    assert notes["id"] in app.state.app_box.about()["kept"]
    admin.delete(f"/api/trash/items/{notes['id']}").raise_for_status()
    assert notes["id"] not in app.state.app_box.about()["kept"]


def test_in_git(admin):
    from lakedojo.git_folders import kind_of, to_content, to_text

    text = to_text("app", OWN_PAGE)
    assert kind_of("x/Notes.app.json") == "app"
    assert json.loads(to_content("Notes.app.json", text.encode())) == json.loads(OWN_PAGE)
    assert to_content("Notes.app.json", b'{"files": 1}') is None


def test_what_it_keeps_is_in_a_backup(admin, notes):
    from .test_backups import back_up, put_back

    address = opened(admin, notes)
    admin.post(f"{address}notes", json={"text": "before"})
    folder = app.state.app_box.place.parent / "apps" / str(notes["id"]) / "data"
    (folder / "sub").mkdir()
    (folder / "sub" / "text.txt").write_text("a file")
    name = back_up(admin)
    admin.post(f"{address}notes", json={"text": "after"})
    (folder / "sub" / "text.txt").write_text("changed")
    later = new_app(admin, files(index__html="later"))
    deploy(admin, later)
    assert put_back(admin, name)["error"] is None
    with sqlite3.connect(folder / "data.db") as db:
        assert db.execute("SELECT text FROM notes").fetchall() == [("before",)]
    assert (folder / "sub" / "text.txt").read_text() == "a file"
    assert later["id"] not in app.state.app_box.about()["kept"]


@pytest.mark.parametrize("template", ["streamlit", "page"])
def test_new_apps_work_at_once(admin, template):
    reply = admin.post("/api/apps/new", json={"name": "Mine", "template": template})
    assert reply.status_code == 201, reply.text
    deploy(admin, reply.json())
    address = opened(admin, reply.json())
    assert admin.get(address).status_code == 200
    if template == "streamlit":
        shapes = admin.get(f"{address}_lakedojo/maps/world_110m.json").json()["objects"]["countries"]
        assert {"BEL", "FRA", "USA"} <= {country["id"] for country in shapes["geometries"]}
    else:
        assert admin.get(f"{address}visits").json()[0] == {"day": "Monday", "visits": 12}
        admin.post(f"{address}notes", json={"text": "hi"}).raise_for_status()
        assert admin.get(f"{address}notes").json() == [{"text": "hi", "person": "Ada"}]


def test_the_example_brings_its_table(admin, person, monkeypatch):
    added = []
    monkeypatch.setattr("lakedojo.samples.add_sample", lambda name, *_: added.append(name))
    wanted = {"name": "CO₂", "template": "co2"}
    assert person("vic", "viewer").post("/api/apps/new", json=wanted).status_code == 403
    assert admin.post("/api/apps/new", json=wanted).status_code == 201
    assert added == ["co2"]
    make_schema(admin, "samples")
    sql(admin, "CREATE TABLE samples.co2 AS SELECT 1 AS country")
    refused = admin.post("/api/apps/new", json=wanted)
    assert refused.status_code == 422 and "iso_code" in refused.json()["detail"]
    sql(admin, "DROP TABLE samples.co2")
    sql(
        admin,
        "CREATE TABLE samples.co2 AS SELECT 'France' AS country, 'FRA' AS iso_code, 2020 AS year, "
        "1.5 AS co2, 2.5 AS co2_per_capita",
    )
    assert admin.post("/api/apps/new", json=wanted).status_code == 201
    assert added == ["co2"]


def test_an_error_shows_only_the_app(admin):
    item = new_app(admin, files(app__py="import json\n\njson.loads('')"))
    problem = deploy(admin, item, good=False)["detail"]
    assert "app.py" in problem and "JSONDecodeError" in problem and "lakedojo_page" not in problem


def test_tells_when_a_browser_blocks_the_scripts(admin, app_service, person):
    item = admin.post("/api/apps/new", json={"name": "Page", "template": "page"}).json()
    deploy(admin, item | {"version": item.get("version", 1)})
    page = opened(admin, item)
    ticket = page.strip("/").split("/")[-1]

    def blocked(client, name=ticket):
        return client.get(f"/api/apps/{item['id']}/blocked", params={"ticket": name})

    assert blocked(admin).json() == {"blocked": False}, "nothing was asked yet"
    admin.get(page)
    admin.get(page + "style.css")
    assert blocked(admin).json() == {"blocked": True}
    admin.get(page + "page.js")
    assert blocked(admin).json() == {"blocked": False}
    assert blocked(admin, "other").status_code == 404
    assert blocked(person("ed", "editor")).status_code == 404


def test_too_many_files(admin, person):
    """An app may not fill the room that all apps share."""
    program = """
import os
from fastapi import FastAPI

app = FastAPI()


@app.post("/fill")
def fill(count: int):
    for number in range(count):
        with open(os.path.join(os.environ["LAKEDOJO_APP_DATA"], f"big{number}"), "wb") as file:
            file.write(bytes(25 * 2**20))
    return count


@app.post("/one")
def one():
    path = os.path.join(os.environ["TMPDIR"], "big")
    try:
        open(path, "wb").write(bytes(50 * 2**20))
    except OSError as problem:
        return str(problem)
    finally:
        os.remove(path)
"""
    item = new_app(admin, files(app__py=program, index__html="Full"))
    deploy(admin, item)
    address = opened(admin, item)
    assert "File too large" in admin.post(f"{address}one").json()
    assert admin.post(f"{address}fill", params={"count": 1}).json() == 1
    time.sleep(1.5)
    assert admin.get(f"/api/apps/{item['id']}/log").json()["running"] is True
    admin.post(f"{address}fill", params={"count": 2})
    until = time.time() + 10
    while (log := admin.get(f"/api/apps/{item['id']}/log").json())["running"] and time.time() < until:
        time.sleep(0.2)
    assert (
        not log["running"]
        and "so it was stopped" in log["text"]
        and "40 MB is the most" in log["text"]
        and log["stored"] > 40
        and log["most"] == 40
    )
    # It doesn't start again by itself, and says why.
    reply = admin.get(address)
    assert reply.status_code == 503 and "Clear what it stores" in reply.json()["detail"]
    # Only who may change the app can clear what it stores. Then it runs again.
    share(admin, item)
    assert person("vic", "viewer").delete(f"/api/apps/{item['id']}/stored").status_code == 403
    assert admin.delete(f"/api/apps/{item['id']}/stored").status_code == 204
    assert admin.get(address).text == "Full"
    log = admin.get(f"/api/apps/{item['id']}/log").json()
    assert log["running"] and log["stored"] == 0
