"""Check that an update keeps everything: fill an older version, update it, and look again.

    python3 tests/upgrade.py fill [http://localhost:8080]     in a new, empty installation
    docker compose up -d --wait --build                       with the newer code
    python3 tests/upgrade.py check [http://localhost:8080]

Works from step 5 on, the first version with notebooks.
"""

import json
import sys
import uuid
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

WHAT = sys.argv[1]
ADDRESS = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8080"
PASSWORD = "only for this check"
ROWS = [[str(n), city, f"{n}.5"] for n, city in enumerate(["Metz", "Lyon", "Köln", "Gent"] * 500, 1)]
CSV = "id,city,amount\n" + "\n".join(",".join(row) for row in ROWS)
SUM = "SELECT city, count(*) AS n, sum(amount) AS total FROM shop.orders GROUP BY city ORDER BY city"


class Person:
    def __init__(self, name: str) -> None:
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.account = {"email": f"{name}@example.com", "password": PASSWORD}
        self.name = name

    def call(self, path: str, body=None, method: str | None = None):
        kind = "application/json"
        if isinstance(body, bytes):
            data, kind = body, "application/octet-stream"
        else:
            data = None if body is None else json.dumps(body).encode()
        reply = self.opener.open(
            Request(f"{ADDRESS}/api{path}", data, {"Content-Type": kind}, method=method), timeout=300
        ).read()
        try:
            return json.loads(reply) if reply else None
        except ValueError:
            return reply

    def run(self, sql: str) -> list:
        result = self.call("/runs", {"id": str(uuid.uuid4()), "sql": sql})
        if result.get("error"):
            raise SystemExit(f"FAILED {sql}\n{result['error']}")
        return result["rows"]

    def cell(self, notebook: int, cell: dict) -> str:
        run = self.call(f"/notebooks/{notebook}/cells/{cell['id']}/run", cell | {"source": cell["source"]})
        text = self.opener.open(f"{ADDRESS}/api/notebooks/runs/{run['id']}", timeout=300).read()
        return text.decode()


def expect(what: str, seen, wanted) -> None:
    global failed
    good = seen == wanted
    failed += not good
    print(
        "ok    " if good else "FAILED", what, "" if good else f"\n  {str(seen)[:500]}\n  {str(wanted)[:500]}"
    )


failed = 0
ana, ben, vic = Person("ana"), Person("ben"), Person("vic")
CELLS = [
    {"id": "one", "type": "sql", "name": "sold", "source": SUM},
    {"id": "two", "type": "python", "source": "print('rows', len(sold), int(sold['n'].sum()))"},
]

if WHAT == "fill":
    ana.call("/setup", {"name": "ana", **ana.account})
    for person, role in ((ben, "editor"), (vic, "viewer")):
        ana.call("/users", {"name": person.name, **person.account, "role": role})
        person.call("/login", person.account)
    ben.call("/schemas", {"name": "shop"})
    preview = ben.call("/uploads", CSV.encode())
    ben.call(
        "/schemas/shop/tables",
        {"upload_id": preview["upload_id"], "name": "orders", "columns": preview["columns"]},
    )
    ben.call("/schemas/shop/files?filename=notes.txt", "Größe: 5 m²".encode())
    people = {person["name"]: person["id"] for person in ben.call("/people")}
    readers = [{"user_id": people["vic"], "level": "read"}]
    ben.call("/schemas/shop/access", {"everyone": None, "people": readers}, "PUT")
    folder = ben.call("/folders", {"name": "Reports"})["id"]
    query = ben.call("/items", {"kind": "query", "name": "Sold", "content": SUM, "folder_id": folder})["id"]
    ben.call(f"/items/{query}/access", {"everyone": "read", "people": []}, "PUT")
    ben.call("/items", {"kind": "notebook", "name": "Look", "content": json.dumps({"cells": CELLS})})
    print("Filled. Now update, and run this again with check.")
else:
    for person in (ana, ben, vic):
        person.call("/login", person.account)
    expect("the people", sorted(p["role"] for p in ana.call("/users")), ["admin", "editor", "viewer"])
    # Several workspaces came later. Everything from before is in the first one.
    places = [[one["name"] for one in person.call("/me").get("workspaces", [])] for person in (ana, ben, vic)]
    expect("everyone is in the workspace Main", places, [["Main"]] * 3)
    cities = sorted({row[1] for row in ROWS})
    wanted = [
        [city, "500", str(sum(float(amount) for _, name, amount in ROWS if name == city))] for city in cities
    ]
    expect("the table", ben.run(SUM), wanted)
    expect("the table for someone who may read it", vic.run(SUM), wanted)
    file = ben.call("/schemas/shop")["files"][0]
    content = ben.opener.open(f"{ADDRESS}/api/schemas/shop/files/{file['id']}").read().decode()
    expect("the file", (file["name"], content), ("notes.txt", "Größe: 5 m²"))
    items = {item["name"]: item for item in ben.call("/items")}
    expect("the query and the notebook", sorted(items), ["Look", "Sold"])
    expect("the folder", [f["name"] for f in ben.call("/folders")], ["Reports"])
    expect("the query is in it", items["Sold"]["folder_id"] is not None, True)
    expect("what is shared", [item["name"] for item in vic.call("/items")], ["Sold"])
    notebook = items["Look"]["id"]
    ben.cell(notebook, CELLS[0])
    expect("the notebook runs", "rows 4 2000" in ben.cell(notebook, CELLS[1]), True)
    ben.run("INSERT INTO shop.orders VALUES (2001, 'Metz', 1.0)")
    expect("the table can change", ben.run("SELECT count(*) FROM shop.orders"), [["2001"]])
    try:
        vic.run("DELETE FROM shop.orders")
        expect("a reader can't change it", "changed", "refused")
    except (HTTPError, SystemExit):
        expect("a reader can't change it", True, True)
sys.exit(1 if failed else 0)
