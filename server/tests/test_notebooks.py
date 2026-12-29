import json
import os
import threading
import time

import pytest

from lakedojo.main import app

from .test_catalog import make_schema, make_table

pytestmark = pytest.mark.usefixtures("python")


def notebook(client, *cells, name="Notes"):
    content = json.dumps({"cells": [{"id": f"c{i}", **cell} for i, cell in enumerate(cells)]})
    reply = client.post("/api/items", json={"kind": "notebook", "name": name, "content": content})
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def start(client, book, source, kind="python", name="", cell="c0"):
    body = {"type": kind, "source": source, "name": name}
    return client.post(f"/api/notebooks/{book}/cells/{cell}/run", json=body)


def follow(client, run_id):
    reply = client.get(f"/api/notebooks/runs/{run_id}")
    assert reply.status_code == 200
    return [event for line in reply.text.splitlines() if (event := json.loads(line))["type"] != "started"]


def run(client, book, source, **options):
    reply = start(client, book, source, **options)
    assert reply.status_code == 202, reply.text
    *shown, end = follow(client, reply.json()["id"])
    return end["status"], shown


def test_sql_result_in_python(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    book = notebook(admin)
    status, shown = run(
        admin, book, "SELECT id, score, joined FROM sales.people ORDER BY id", kind="sql", name="df"
    )
    assert status == "done" and shown[0]["rows"][0] == ["1", "1.5", "2025-12-31"]
    status, shown = run(admin, book, "print(df.id.sum())\ndf[['id', 'score']]", cell="c1")
    assert status == "done"
    assert shown[0] == {"type": "text", "text": "3\n"}
    assert shown[1]["type"] == "table" and shown[1]["rows"] == [["1", "1.5"], ["2", None]]

    # Results are still there when the page is opened again.
    results = admin.get(f"/api/notebooks/{book}/results").json()
    assert results["running"] is None
    assert results["cells"]["c1"]["outputs"] == shown
    assert admin.get("/api/runs").json()[0]["sql"].startswith("SELECT id, score")

    run(admin, book, "SELECT 1 AS a, 2 AS a, TIMESTAMPTZ '2026-07-01 12:00Z' AS t", kind="sql", name="df")
    assert (
        run(admin, book, "print(*df.columns, df.t[0])")[1][0]["text"] == "a a_1 t 2026-07-01 12:00:00+00:00\n"
    )


def test_errors_and_charts(admin):
    book = notebook(admin)
    status, shown = run(admin, book, "x = 1\nx / 0")
    assert status == "failed" and "ZeroDivisionError: division by zero" in shown[0]["text"]
    assert "\x1b" not in shown[0]["text"]
    status, shown = run(admin, book, "import matplotlib.pyplot as plt\nplt.plot([x, 2]);")
    assert status == "done" and shown[0]["type"] == "image"
    status, shown = run(admin, book, "SELECT * FROM nowhere.at_all", kind="sql", name="df")
    assert status == "failed" and "does not exist" in shown[0]["text"]
    assert start(admin, book, "1", name="not a name").status_code == 422
    assert start(admin, book, "1", name="import").status_code == 422


@pytest.mark.parametrize(
    ("code", "variables_survive"),
    [
        ("while True: pass", True),
        ("import time\nwhile True:\n    try: time.sleep(9)\n    except KeyboardInterrupt: pass", False),
    ],
)
def test_stop_a_stuck_cell(admin, code, variables_survive):
    book = notebook(admin)
    run(admin, book, "x = 41")
    run_id = start(admin, book, code).json()["id"]
    assert start(admin, book, "x").status_code == 409
    time.sleep(1)
    assert admin.get(f"/api/notebooks/{book}/results").json()["running"] == {"id": run_id, "cell": "c0"}
    assert admin.post(f"/api/notebooks/runs/{run_id}/stop").status_code == 204
    assert follow(admin, run_id)[-1]["status"] == "stopped"
    status, shown = run(admin, book, "x + 1")
    assert (status == "done") == variables_survive
    assert variables_survive or "NameError" in shown[0]["text"]


def test_crash_and_restart(admin):
    book = notebook(admin)
    status, shown = run(admin, book, "import os\nos._exit(1)")
    assert status == "failed" and "Python stopped by itself" in shown[0]["text"]
    assert run(admin, book, "x = 1")[0] == "done"
    assert admin.post(f"/api/notebooks/{book}/restart").status_code == 204
    assert run(admin, book, "x")[0] == "failed"


def test_shared_notebook_keeps_people_apart(admin, person):
    make_schema(admin)
    make_table(admin).raise_for_status()
    vi = person("vi", "viewer")
    book = notebook(admin, {"type": "sql", "source": "SELECT * FROM sales.people", "name": "df"})
    assert start(vi, book, "1").status_code == 404
    assert vi.get(f"/api/notebooks/{book}/results").status_code == 404
    admin.put(f"/api/items/{book}/access", json={"everyone": "read", "people": []}).raise_for_status()

    run(admin, book, "SELECT * FROM sales.people", kind="sql", name="df")
    first = start(admin, book, "secret = 1").json()["id"]
    follow(admin, first)
    assert vi.get(f"/api/notebooks/runs/{first}").status_code == 404
    assert vi.post(f"/api/notebooks/runs/{first}/stop").status_code == 404
    assert vi.get(f"/api/notebooks/{book}/results").json()["cells"] == {}
    status, shown = run(vi, book, "SELECT * FROM sales.people", kind="sql", name="df")
    assert status == "failed" and "don't have access" in shown[0]["text"]
    status, shown = run(vi, book, "secret")
    assert status == "failed" and "NameError" in shown[0]["text"]


def test_only_valid_notebooks(admin):
    cell = {"id": "a", "type": "python", "source": ""}
    for cells in ([{**cell, "type": "java"}], [cell, cell], "x"):
        body = {"kind": "notebook", "name": "x", "content": json.dumps({"cells": cells})}
        assert admin.post("/api/items", json=body).status_code == 422
    query = admin.post("/api/items", json={"name": "q", "content": "SELECT 1"}).json()["id"]
    assert start(admin, query, "1").status_code == 404


def test_removed_cells_lose_their_results(admin):
    cells = [{"id": cell, "type": "python", "source": "1"} for cell in ("c0", "c1")]
    book = notebook(admin, *cells)
    run(admin, book, "1", cell="c0")
    run(admin, book, "1", cell="c1")
    change = {"version": 1, "content": json.dumps({"cells": cells[1:]})}
    assert admin.patch(f"/api/items/{book}", json=change).status_code == 200
    assert list(admin.get(f"/api/notebooks/{book}/results").json()["cells"]) == ["c1"]


def test_sql_result_for_rust(admin):
    book = notebook(admin)
    where = "import glob\nlen(glob.glob('.sql-*-df.arrow'))"
    body = {"type": "sql", "source": "SELECT 1 AS a", "name": "df"}
    for for_rust in (False, True):
        reply = admin.post(f"/api/notebooks/{book}/cells/c0/run", json={**body, "for_rust": for_rust})
        assert follow(admin, reply.json()["id"])[-1]["status"] == "done"
        assert run(admin, book, where)[1][-1]["text"] == f"{int(for_rust)}\n"
    assert run(admin, book, "print(df.a[0])")[1][0]["text"] == "1\n"


def test_rust_not_installed(admin):
    status, shown = run(admin, notebook(admin), "1 + 1", kind="rust")
    assert status == "failed" and shown[0]["text"].startswith("Rust is not installed here.")


def test_plotly_and_sums(admin):
    book = notebook(admin, {"type": "sql", "source": ""})
    query = "SELECT 'Peru' AS country, sum(n) AS total, sum(n * 0.5) AS half FROM range(4) t(n)"
    status, shown = run(admin, book, query, kind="sql", name="df")
    assert status == "done" and [c["type"] for c in shown[0]["columns"]] == [
        "text", "whole number", "decimal number"
    ]  # fmt: skip
    # Charts treat numbers that are Python objects as words.
    _, shown = run(admin, book, "print(*df.dtypes[1:], *df.iloc[0, 1:])")
    assert shown[0]["text"] == "int64 float64 6.0 3.0\n"
    source = "import plotly.express as px\npx.choropleth(df, locations='country', color='total')"
    status, shown = run(admin, book, source)
    assert status == "done" and [output["type"] for output in shown] == ["plotly"]
    assert shown[0]["figure"]["data"][0]["type"] == "choropleth"


def test_stop_while_python_starts(admin):
    state, user = app.state, admin.get("/api/me").json()["id"]
    events = []
    work = threading.Thread(target=lambda: events.extend(state.python.run(user, 1, "print('ran')")))
    work.start()
    time.sleep(0.2)
    state.python.interrupt(user, 1)
    work.join(30)
    assert events[-1] == {"type": "end", "status": "stopped"} and "text" not in [e["type"] for e in events]
    assert list(state.python.run(user, 1, "print('ran')"))[0]["text"] == "ran\n"


def test_too_many_files(admin):
    """One person's notebooks may not fill the room that all notebooks share."""
    book, other = notebook(admin), notebook(admin, name="Other")
    assert run(admin, other, "kept = 1")[0] == "done"
    # One file can't grow past the limit either.
    check = "try:\n    open('one', 'wb').write(bytes(30 * 2**20) * 2)\nexcept OSError as problem:\n"
    check += "    print(problem)\nfinally:\n    __import__('os').remove('one')"
    status, shown = run(admin, book, check)
    assert status == "done" and "File too large" in shown[0]["text"], shown
    fill = (
        "import time\nfor i in range(3):\n    open(f'big{i}', 'wb').write(bytes(20 * 2**20))\ntime.sleep(30)"
    )
    status, shown = run(admin, book, fill)
    assert status == "failed" and "40 MB is the most" in shown[-1]["text"], shown
    # Everything of this person was ended, and the files are gone.
    status, shown = run(
        admin, other, "import os\nprint('kept' in globals(), [n for n in os.listdir() if n[0] != '.'])"
    )
    assert status == "done" and shown[0]["text"] == "False []\n", shown


def test_helper_programs_are_left_alone(admin):
    book = notebook(admin)
    helper = "import subprocess, time\nsubprocess.Popen(['true'])\ntime.sleep(4)\nprint('fine')"
    assert run(admin, book, helper) == ("done", [{"type": "text", "text": "fine\n"}])


@pytest.mark.skipif(os.geteuid() != 0, reason="each person only has a system user of their own under root")
def test_shared_memory_counts_too(admin):
    """What is whose in the shared memory shows by its system user, as in the container."""
    book = notebook(admin)
    shared = "import time\nopen('/dev/shm/lakedojo-test', 'wb').write(bytes(30 * 2**20))\n"
    shared += "open('here', 'wb').write(bytes(20 * 2**20))\ntime.sleep(30)"
    status, shown = run(admin, book, shared)
    assert status == "failed" and "40 MB is the most" in shown[-1]["text"], shown
    status, shown = run(admin, book, "import os\nprint(os.path.exists('/dev/shm/lakedojo-test'))")
    assert shown[0]["text"] == "False\n"
