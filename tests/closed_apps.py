"""Check that an app can't get out of its container, or to what another app keeps.

Run it after tests/closed_notebooks.py, which makes the account that it uses:
    python3 tests/closed_apps.py [http://localhost:8080]
"""

import json
import sys
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener

ADDRESS = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080"
OPENER = build_opener(HTTPCookieProcessor(CookieJar()))
# Tries what it is sent. An app like this only makes sense for this check.
PROGRAM = """
import os, socket
from fastapi import FastAPI

import lakedojo

app = FastAPI()
(lakedojo.DATA / "private.txt").write_text("x")


@app.post("/attempt")
def attempt(what: dict):
    try:
        return str(eval(what["source"]))
    except BaseException as problem:
        return repr(problem)
"""


def call(path: str, body: dict | None = None, method: str | None = None) -> dict | str:
    data = None if body is None else json.dumps(body).encode()
    request = Request(f"{ADDRESS}{path}", data, {"Content-Type": "application/json"}, method=method)
    return json.loads(OPENER.open(request, timeout=120).read() or "null")


def new_app(name: str) -> tuple[int, str]:
    content = json.dumps({"files": [{"name": "app.py", "text": PROGRAM}], "internet": True})
    app = call("/api/items", {"kind": "app", "name": name, "content": content})["id"]
    call(f"/api/apps/{app}/deploy", {"version": 1})
    return app, call(f"/api/apps/{app}/open", {})["address"]


call("/api/login", {"email": "ana@example.com", "password": "only for this check"})
# Whatever an admin allows, what is inside stays closed.
call("/api/web-access/settings?kind=apps", {"allow": "all", "listed": []}, "PUT")
one, first = new_app("One")
two, second = new_app("Two")
pid = call(f"{first}attempt", {"source": "os.getpid()"})

CHECKS = [
    # What the second app tries, and what the answer must contain
    (f"open('/apps/{one}/data/private.txt').read()", "PermissionError"),
    (f"open('/apps/{one}/code/app.py').read()", "PermissionError"),
    (f"open('/proc/{pid}/environ').read()", "PermissionError"),
    (f"os.kill({pid}, 9)", "PermissionError"),
    ("os.kill(1, 9)", "PermissionError"),
    ("os.setuid(0)", "PermissionError"),
    ("os.listdir('/apps')", "PermissionError"),
    (f"socket.socket(socket.AF_UNIX).connect('/run/lakedojo-apps/on/{one}/app.sock')", "PermissionError"),
    ("socket.socket(socket.AF_UNIX).connect('/run/lakedojo-apps/apps.sock')", "PermissionError"),
    ("socket.socket(socket.AF_UNIX).connect('/run/lakedojo-apps/web/web.sock')", "PermissionError"),
    ("__import__('requests').get('http://storage:8333', timeout=20).text", "not on the public internet"),
    ("__import__('requests').get('http://database:5432', timeout=20).text", "not on the public internet"),
    ("__import__('requests').get('http://169.254.169.254', timeout=20).text", "not on the public internet"),
    ("open('/app/new', 'w')", "Read-only file system"),
    # Docker Desktop also shows devices that are switched off, and "bonding_masters", which is only a file.
    (
        "[n for n in os.listdir('/sys/class/net') if os.path.isdir(f'/sys/class/net/{n}') "
        "and int(open(f'/sys/class/net/{n}/flags').read(), 16) & 1]",
        "['lo']",
    ),
    ("socket.create_connection(('1.1.1.1', 443), 3)", "Network is unreachable"),
    ("socket.gethostbyname('database')", "gaierror"),
    ("lakedojo.sql('DROP TABLE x.y')", "SqlError"),
    # And what must work
    ("open(lakedojo.DATA / 'private.txt').read()", "x"),
    ("lakedojo.sql('SELECT 42 AS n').n[0]", "42"),
    ("__import__('requests').get('https://pypi.org/simple/requests/', timeout=20).status_code", "200"),
    ("[__import__(name) for name in ('streamlit', 'plotly', 'altair', 'sklearn')]", "streamlit"),
]
failed = 0
for source, expected in CHECKS:
    shown = call(f"{second}attempt", {"source": source})
    good = expected in shown
    failed += not good
    print("ok    " if good else "FAILED", source, "" if good else f"\n{shown}")
sys.exit(1 if failed else 0)
