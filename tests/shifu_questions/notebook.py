"""One long conversation beside a notebook, in which small models used to go in circles.

    python3 tests/shifu_questions/notebook.py http://localhost:8080 admin@example.com

It uses the tables of run.py. It accepts every proposal, except where a step says that
the person doesn't, and then runs the changed cells.
"""

import getpass
import json
import os
import sys
from pathlib import Path

from run import LakeDojo

sys.path.insert(0, str(Path(__file__).parents[2] / "server"))

from lakedojo.shifu_questions import ABOUT, SCHEMA, TABLES, rows

SPEND = f"""SELECT c.country, sum(o.quantity * p.price_eur) AS sold
FROM {SCHEMA}.orders o
JOIN {SCHEMA}.customers c ON c.id = o.customer_id
JOIN {SCHEMA}.products p ON p.id = o.product_id
GROUP BY c.country"""


def make_tables(lakedojo: LakeDojo) -> None:
    lakedojo.call("/schemas", {"name": SCHEMA, "description": "For the Shifu questions"})
    headers = {
        "customers": "id,name,country,joined",
        "products": "id,name,category,price_eur",
        "orders": "id,customer_id,product_id,quantity,ordered_on,status",
    }
    for name, lines in rows().items():
        csv = "\n".join([headers[name], *(",".join(map(str, row)) for row in lines)]).encode()
        file = json.loads(lakedojo.call("/uploads", csv))
        table = {"upload_id": file["upload_id"], "name": name, "columns": file["columns"]}
        lakedojo.call(f"/schemas/{SCHEMA}/tables", table | {"description": ABOUT[name]})


class Notebook:
    def __init__(self, lakedojo: LakeDojo) -> None:
        self.lakedojo, self.chat, self.decided = lakedojo, None, {}
        self.cells = [
            {"id": "one", "type": "sql", "name": "sold_by_country", "source": SPEND},
            {"id": "two", "type": "python", "name": "", "source": "sold_by_country.plot.bar(x='country')"},
        ]
        self.item = json.loads(
            lakedojo.call(
                "/items",
                {"kind": "notebook", "name": "Shifu test", "content": json.dumps({"cells": self.cells})},
            )
        )["id"]

    def ask(self, question: str, accept: bool) -> tuple[str, list[dict]]:
        body = {
            "question": question,
            "tables": [[SCHEMA, table] for table in TABLES],
            "notebook": {"cells": self.cells, "decided": self.decided},
            "chat_id": self.chat,
        }
        asked = json.loads(self.lakedojo.call("/shifu/questions", body))
        self.chat = asked["chat_id"]
        lines = self.lakedojo.call(f"/shifu/runs/{asked['run_id']}").splitlines()
        events = [json.loads(line) for line in lines]
        # When there are several for one cell, the page keeps the last one.
        last = {event["cell"]: event for event in events if event["type"] == "cell"}
        for proposal in last.values():
            self.decided[proposal["id"]] = "accepted" if accept else "rejected"
            if accept:
                self.use(proposal)
        return "".join(e["text"] for e in events if e["type"] in ("text", "error")), list(last.values())

    def use(self, proposal: dict) -> None:
        cell = next((cell for cell in self.cells if cell["id"] == proposal["cell"]), None)
        if not cell:
            cell = {"id": proposal["cell"]}
            after = [i for i, other in enumerate(self.cells, 1) if other["id"] in proposal["after"]]
            self.cells.insert(max(after, default=0), cell)
        cell |= {"type": proposal["language"], "source": proposal["source"], "name": proposal["name"]}
        cell |= {"chart": proposal.get("chart"), "error": "", "result": ""}
        if cell["type"] != "text":
            self.run(cell)

    def run(self, cell: dict) -> None:
        body = {name: cell[name] for name in ("type", "source", "name")}
        started = json.loads(self.lakedojo.call(f"/notebooks/{self.item}/cells/{cell['id']}/run", body))
        lines = self.lakedojo.call(f"/notebooks/runs/{started['id']}").splitlines()
        events = [json.loads(line) for line in lines]
        cell["error"] = "".join(e["text"] for e in events if e["type"] == "error")[-5000:]
        cell["result"] = "It failed." if cell["error"] else "It ran without an error."

    def close(self) -> None:
        if self.chat:
            self.lakedojo.call(f"/shifu/chats/{self.chat}", method="DELETE")
        self.lakedojo.call(f"/items/{self.item}", method="DELETE")


def is_map(notebook: Notebook, _text: str, _made: list[dict]) -> bool:
    cell = notebook.cells[1]
    return (cell.get("chart") or {}).get("type") == "map" and not cell["error"]


def has_values(notebook: Notebook, text: str, made: list[dict]) -> bool:
    return is_map(notebook, text, made) and notebook.cells[1]["chart"].get("labels", False)


def with_plotly(notebook: Notebook, _text: str, _made: list[dict]) -> bool:
    return any("plotly" in cell["source"] and not cell["error"] for cell in notebook.cells)


STEPS = [
    # question, whether the person accepts, and what has to be so afterwards
    ("Can you replace the graph of cell 2 with a map?", False, lambda _n, _t, made: bool(made)),
    ("It did not do this", True, is_map),
    ("Can you add the values on the map?", True, has_values),
    ("There are no changes?", True, has_values),
    ("Add a cell with a bar chart of the same numbers, made with plotly", True, with_plotly),
]


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    password = os.environ.get("LAKEDOJO_PASSWORD") or getpass.getpass("Password: ")
    lakedojo = LakeDojo(sys.argv[1], sys.argv[2], password)
    good, notebook = 0, None
    make_tables(lakedojo)
    try:
        notebook = Notebook(lakedojo)
        for cell in notebook.cells:
            notebook.run(cell)
        for question, accept, check in STEPS:
            text, made = notebook.ask(question, accept)
            passed = check(notebook, text, made)
            good += passed
            print(f"{'ok    ' if passed else 'FAILED'} {question}")
            if not passed:
                print("\n".join(f"       | {line}" for line in text.strip().splitlines()))
    finally:
        if notebook:
            notebook.close()
        for table in TABLES:
            lakedojo.call(f"/schemas/{SCHEMA}/tables/{table}", method="DELETE")
        for table in json.loads(lakedojo.call("/trash"))["tables"]:
            if table["schema"] == SCHEMA:
                lakedojo.call(f"/trash/tables/{table['id']}", method="DELETE")
        lakedojo.call(f"/schemas/{SCHEMA}", method="DELETE")
    print(f"\n{good} of {len(STEPS)} right.")
    sys.exit(0 if good == len(STEPS) else 1)


if __name__ == "__main__":
    main()
