"""Check that notebook code can't get out of its container or to another person's work.

Runs against a new, empty installation, because it creates the first account:
    python3 tests/closed_notebooks.py [http://localhost:8080]
"""

import json
import sys
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener

ADDRESS = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080"
PASSWORD = "only for this check"


class Person:
    def __init__(self):
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))

    def call(self, path: str, body: dict | None = None, method: str | None = None) -> str:
        data = None if body is None else json.dumps(body).encode()
        request = Request(f"{ADDRESS}/api{path}", data, {"Content-Type": "application/json"}, method=method)
        return self.opener.open(request, timeout=120).read().decode()

    def open_notebook(self) -> None:
        item = {"kind": "notebook", "name": "Check", "content": '{"cells": []}'}
        self.notebook = json.loads(self.call("/items", item))["id"]

    def run(self, source: str, language: str = "python") -> str:
        """What the cell shows, as one text."""
        cell = {"type": language, "source": source}
        run = json.loads(self.call(f"/notebooks/{self.notebook}/cells/check/run", cell))
        events = [json.loads(line) for line in self.call(f"/notebooks/runs/{run['id']}").splitlines()]
        return "".join(event.get("text", "") for event in events)


def account(name: str) -> dict:
    return {"name": name, "email": f"{name}@example.com", "password": PASSWORD}


ana, ben = Person(), Person()
ana.call("/setup", account("ana"))
ana.call("/users", {**account("ben"), "role": "editor"})
ben.call("/login", {"email": "ben@example.com", "password": PASSWORD})
ana.open_notebook()
ben.open_notebook()

home, pid = ana.run("import os; open('private.txt', 'w').write('x'); print(os.getcwd(), os.getpid())").split()
ben.run("import os, socket, glob, requests")

CHECKS = [
    # What Ben tries, and what the answer must contain
    (f"open('{home}/private.txt').read()", "PermissionError"),
    (f"os.listdir('{home}')", "PermissionError"),
    (f"open('/proc/{pid}/environ').read()", "PermissionError"),
    (f"os.kill({pid}, 9)", "PermissionError"),
    ("os.kill(1, 9)", "PermissionError"),
    ("os.setuid(0)", "PermissionError"),
    ("os.listdir('/work/python')", "PermissionError"),
    ("socket.socket(socket.AF_UNIX).connect('/run/lakedojo/notebooks.sock')", "PermissionError"),
    ("open('/app/new', 'w')", "Read-only file system"),
    # Docker Desktop also shows devices that are switched off, and "bonding_masters", which is only a file.
    (
        "[n for n in os.listdir('/sys/class/net') if os.path.isdir(f'/sys/class/net/{n}') "
        "and int(open(f'/sys/class/net/{n}/flags').read(), 16) & 1]",
        "['lo']",
    ),
    ("socket.create_connection(('1.1.1.1', 443), 3)", "Network is unreachable"),
    ("socket.gethostbyname('database')", "gaierror"),
    ("socket.socket(socket.AF_UNIX).connect('/run/lakedojo/web/web.sock')", "PermissionError"),
    ("requests.get('https://example.com', timeout=20)", "LakeDojo blocked example.com"),
    # And what must work
    ("import duckdb, matplotlib, numpy, pandas, pyarrow, scipy, seaborn, sklearn; print('ready')", "ready"),
    ("x = bytearray(3 * 2**30)", "MemoryError"),
    ("print('still running')", "still running"),
]
RUST_CHECKS = [
    (f'std::fs::read_to_string("{home}/private.txt")', "Permission denied"),
    ('std::fs::read_dir("/work/rust").map(|_| ())', "Permission denied"),
    ('std::os::unix::net::UnixStream::connect("/run/lakedojo/notebooks.sock")', "Permission denied"),
    ('std::fs::write("/opt/rust/evcxr.toml", "")', "Read-only file system"),
    ('std::net::TcpStream::connect("1.1.1.1:443")', "Network is unreachable"),
    ('println!("{}", (1..=10).sum::<i32>())', "55"),
]
CHECKS = [(*check, "python") for check in CHECKS]
if "not installed" not in ben.run("1", "rust"):
    CHECKS += [(*check, "rust") for check in RUST_CHECKS]
failed = 0
for source, expected, language in CHECKS:
    shown = ben.run(source, language)
    good = expected in shown
    failed += not good
    print("ok    " if good else "FAILED", source, "" if good else f"\n{shown}")

# An admin allows every site. Then only the public ones are open.
ana.call("/web-access/settings", {"allow": "all", "listed": []}, "PUT")
for address, expected in [
    ("https://pypi.org/simple/requests/", "answered 200"),
    ("http://pypi.org/simple/requests/", "answered 403 SSL is required"),  # as PyPI itself says it
    ("http://database:5432", "answered 403 database is not on the public internet"),
    ("http://storage:8333", "answered 403 storage is not on the public internet"),
    ("http://app:8080/healthz", "answered 403 app is not on the public internet"),
    ("http://169.254.169.254/latest/meta-data/", "is not on the public internet"),
]:
    source = f"r = requests.get('{address}', timeout=30); print('answered', r.status_code, r.reason)"
    shown = ben.run(source)
    good = expected in shown
    failed += not good
    print("ok    " if good else "FAILED", address, "" if good else f"\n{shown}")

if "private.txt" not in ana.run("print(os.listdir())"):
    failed += 1
    print("FAILED Ana's notebook lost its file")
sys.exit(1 if failed else 0)
