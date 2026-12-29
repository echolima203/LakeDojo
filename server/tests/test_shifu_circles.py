"""A long chat beside a notebook, as a small model and a person had it, with other names and values.

The model asks for a map again and again, says things that are not so, and never hears what became
of its proposals. The answers of the model are scripted here, as wrong as they were.
"""

import pytest

from lakedojo.cell_check import chart_problem, python_problem

from .fake_claude import call, say
from .test_catalog import make_schema, make_table
from .test_other_models import service, use  # noqa: F401
from .test_shifu import answer, proposals

SALES = b"land,country,total\nx,Norway,10\ny,Peru,20\nz,Peru,5\n"
TOTALS = "SELECT country, sum(total) AS sold FROM shop.sales GROUP BY country"
MAP = {"type": "map", "x": "country", "y": ["sold"]}


@pytest.fixture
def shop(admin, service):  # noqa: F811
    make_schema(admin, "shop")
    assert make_table(admin, "shop", "sales", SALES).status_code == 201
    assert use(admin, service).status_code == 204
    return admin


class Person:
    """Has a notebook, and does with proposals what the page would do."""

    def __init__(self, client, model):
        self.client, self.service, self.chat, self.decided = client, model, {}, {}
        self.cells = [
            {"id": "a", "type": "sql", "source": TOTALS, "name": "by_country"},
            {"id": "b", "type": "python", "source": "by_country.plot.bar()", "name": ""},
        ]

    def ask(self, question, *steps):
        self.service.script = [*steps, [say("Done.")]]
        first = len(self.service.requests)
        chat, events = answer(
            self.client, question, notebook={"cells": self.cells, "decided": self.decided}, **self.chat
        )
        self.chat = {"chat_id": chat}
        requests = self.service.requests[first:]
        self.told = requests[0]["messages"][-1]["content"]
        self.answers = [m["content"] for m in requests[-1]["messages"] if m["role"] == "tool"]
        return proposals(events)

    def accept(self, proposal):
        cell = next(cell for cell in self.cells if cell["id"] == proposal["cell"])
        cell |= {"type": proposal["language"], "source": proposal["source"], "name": proposal["name"]}
        cell["chart"] = proposal.get("chart")
        self.decided[proposal["id"]] = "accepted"


def test_the_whole_conversation(shop, service):  # noqa: F811
    person = Person(shop, service)

    # A package that is not there, from a model that thinks it can't be installed.
    plot = "import folium\nfolium.Map()"
    assert not person.ask("Show it on a map", [call("change_cell", cell=2, type="python", source=plot)])
    assert "%pip install" in person.answers[-1] and "That works here" in person.answers[-1]

    # SQL for a Python cell, with a wrong column in the chart. LakeDojo says so, and then it is right.
    wrong = {**MAP, "y": ["total_sold"]}
    made = person.ask(
        "Replace the graph in cell 2 with a map",
        [call("change_cell", cell=2, type="python", source=TOTALS + " ORDER BY 2", chart=wrong)],
        [call("change_cell", cell=2, type="python", source=TOTALS + " ORDER BY 2", chart=MAP)],
    )
    assert "total_sold" in person.answers[-2] and "sold (whole number)" in person.answers[-2]
    assert [(p["language"], p["chart"]["type"]) for p in made] == [("sql", "map")]

    # The person doesn't use it, and the model hears that. So it can't say that the map is there.
    person.decided[made[0]["id"]] = "rejected"
    person.ask("It did not do this")
    assert "not used, so cell 2 doesn't have it" in person.told
    assert '<cell number="2" type="python">' in person.told

    # Now it is accepted. The person then chooses a chart that can't work.
    person.accept(made[0])
    person.ask("Thanks")
    assert "accepted. It is cell 2 now" in person.told and 'chart="map" x="country" y="sold"' in person.told
    person.cells[1]["chart"] = {"type": "combo"}
    person.cells[1]["result"] = (
        "It ran without an error. The person sees no chart, because it needs two numbers."
    )
    person.ask("Where is my map?")
    assert "accepted, but cell 2 was changed after that" in person.told
    assert 'chart="combo"' in person.told and "needs two numbers" in person.told

    # Only the chart, without the code: with the values on the map, which a model said was impossible.
    [labels] = person.ask(
        "Add the values on the map",
        [call("change_cell", cell=2, type="sql", source="", chart={**MAP, "labels": True})],
    )
    assert labels["source"] == person.cells[1]["source"] and labels["chart"]["labels"] is True
    person.accept(labels)
    # The same once more changes nothing.
    again = call("change_cell", cell=2, type="sql", source="", chart={**MAP, "labels": True})
    assert not person.ask("Fix the error in cell 2", [again])
    assert "already exactly like this" in person.answers[-1]


def test_it_stops_after_a_few_mistakes(shop, service):  # noqa: F811
    person = Person(shop, service)
    wrong = [call("change_cell", cell=1, type="sql", source="SELECT nothing FROM shop.sales")]
    assert not person.ask("Fix it", *[wrong] * 4)
    assert "Don't try again" not in person.answers[-2] and "Don't try again" in person.answers[-1]


def test_gets_only_what_fits(shop, service):  # noqa: F811
    person = Person(shop, service)
    for number in range(14):
        person.ask(f"Question {number}!")
    sent = service.requests[-1]
    names = {tool["function"]["name"] for tool in sent["tools"]}
    assert "change_cell" in names and "propose_app" not in names
    rules = sent["messages"][0]["content"]
    assert "\nNotebooks\n" in rules and "\nApps\n" not in rules
    asked = str(sent["messages"])
    assert "Question 0!" not in asked and "Question 1!" in asked
    service.script = [[say("Hello.")]]
    answer(shop, "Hello")
    sent = service.requests[-1]
    names = {tool["function"]["name"] for tool in sent["tools"]}
    assert "change_cell" not in names and "propose_app" in names
    assert "\nNotebooks\n" not in sent["messages"][0]["content"]


def test_a_table_that_another_cell_makes(shop, service):  # noqa: F811
    person = Person(shop, service)
    query = call("change_cell", cell=2, type="sql", source="SELECT * FROM shop.fresh")
    assert not person.ask("Go", [query]) and "shop.fresh is not among" in person.answers[-1]
    person.cells[0]["source"] = "CREATE TABLE shop.fresh AS SELECT 1 AS one"
    assert len(person.ask("Go", [query])) == 1


COLUMNS = [
    {"name": "country", "type": "text"},
    {"name": "day", "type": "date"},
    {"name": "sold", "type": "decimal number"},
]


@pytest.mark.parametrize(
    ("chart", "columns", "problem"),
    [
        ({"type": "map"}, COLUMNS, None),
        ({"type": "map", "x": "sold"}, COLUMNS, "countries"),
        ({"type": "map"}, COLUMNS[2:], "countries"),
        ({"type": "map", "x": "Country"}, COLUMNS, "doesn't give"),
        ({"type": "bar", "y": ["country"]}, COLUMNS, "is none"),
        ({"type": "combo"}, COLUMNS, "two columns"),
        ({"type": "scatter"}, COLUMNS, "two columns"),
        ({"type": "heatmap"}, COLUMNS, None),
        ({"type": "heatmap"}, COLUMNS[1:], "group by"),
        ({"type": "pie"}, COLUMNS[:2], "with numbers"),
    ],
)
def test_charts(chart, columns, problem):
    said = chart_problem({"x": "", "y": [], "split": "", "lat": "", "lon": ""} | chart, columns)
    assert problem in said if problem else said is None


@pytest.mark.parametrize(
    ("source", "problem"),
    [
        ("df.plot()", None),
        ("made_before + 1", None),
        ("other.plot()", "No cell makes other. The SQL cells give: df."),
        ("print(", "not valid Python on line 1"),
        ("import plotly.express as px\npx.bar(df)", None),
        ("import lightgbm", "%pip install"),
        ("%pip install lightgbm\nimport lightgbm", None),
        ("%time x = df.sum()\nif True:\n    %matplotlib inline\nlen(df)", None),
        ("from numpy import *\nzeros(3)", None),
        ("def f(a, *b, **c):\n    return [a, b, c, d for d in b]", "not valid"),
        (
            "f = lambda a: [a + b for b in df.columns]\ntry:\n    f(1)\nexcept OSError as e:\n    print(e)",
            None,
        ),
        ("for i, (k, v) in enumerate(df.items()):\n    display(k, v, i)", None),
    ],
)
def test_python(source, problem):
    said = python_problem(source, ["made_before = 1"], ["df"])
    assert problem in said if problem else said is None
