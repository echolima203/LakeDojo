import io
import json
import uuid
import zipfile

import pytest
from pptx import Presentation

from lakedojo.presentations import Outline, build, shown

from .fake_claude import call, say
from .test_catalog import make_schema, make_table
from .test_shifu import answer, ask, set_up, tool_results

SALES = b"city,day,amount\nMetz,2026-01-01,1200.5\nLyon,2026-01-02,3000\nMetz,2026-01-03,40\n"


@pytest.fixture
def shop(admin, claude):
    set_up(admin)
    make_schema(admin, "shop")
    make_table(admin, "shop", "sales", SALES)
    return admin


def skill(name="Weekly report", **changes):
    body = {"name": name, "description": "The numbers of a week", "steps": "1. Begin with the total."}
    return body | changes


def system(claude):
    return "\n".join(part["text"] for part in claude.requests[-1]["system"])


def test_instructions(shop, person, claude):
    ed = person("ed", "editor")
    assert ed.put("/api/shifu/instructions", json={"text": "x", "for_everyone": True}).status_code == 403
    assert ed.put("/api/shifu/instructions", json={"text": "Call me Ed."}).status_code == 204
    shop.put("/api/shifu/instructions", json={"text": "Amounts are in euros.", "for_everyone": True})
    assert ed.get("/api/shifu/instructions").json() == {
        "everyone": "Amounts are in euros.",
        "mine": "Call me Ed.",
    }
    claude.script = [[say("Hello")], [say("Hello")]]
    answer(ed, "Hi")
    assert "Amounts are in euros." in system(claude) and "Call me Ed." in system(claude)
    # What someone writes for themselves is of no concern to others.
    answer(shop, "Hi")
    assert "Amounts are in euros." in system(claude) and "Call me Ed." not in system(claude)


def test_who_can_change_skills(shop, person):
    ed, vi = person("ed", "editor"), person("vi", "viewer")
    shared = shop.post("/api/shifu/skills", json=skill("For all", for_everyone=True)).json()["id"]
    assert [s["name"] for s in vi.get("/api/shifu/skills").json()] == ["For all"]
    assert ed.put(f"/api/shifu/skills/{shared}", json=skill()).status_code == 403
    assert ed.delete(f"/api/shifu/skills/{shared}").status_code == 403
    assert ed.post("/api/shifu/skills", json=skill(for_everyone=True)).status_code == 403
    mine = ed.post("/api/shifu/skills", json=skill()).json()["id"]
    assert ed.post("/api/shifu/skills", json=skill("weekly REPORT")).status_code == 409
    assert ed.put(f"/api/shifu/skills/{mine}", json=skill(for_everyone=True)).status_code == 403
    assert ed.put(f"/api/shifu/skills/{mine}", json=skill("Month")).status_code == 200
    for other in (vi, shop):
        assert "Month" not in other.get("/api/shifu/skills").text
        assert other.delete(f"/api/shifu/skills/{mine}").status_code == 404
        assert ask(other, "Go", skill=mine).status_code == 404
    assert ed.delete(f"/api/shifu/skills/{mine}").status_code == 204


def test_skills_are_used(shop, claude):
    shop.post("/api/shifu/skills", json=skill(for_everyone=True, steps="For everyone"))
    mine = shop.post("/api/shifu/skills", json=skill(steps="My own steps")).json()["id"]
    claude.script = [[call("use_skill", name="weekly report")], [say("Done")]]
    _, events = answer(shop, "Make the report")
    assert system(claude).count("- Weekly report: The numbers of a week") == 1
    assert tool_results(claude)[0]["content"] == "My own steps"
    assert events[0] == {"type": "skill", "name": "Weekly report"}
    claude.script = [[say("Done")]]
    chat, _ = answer(shop, "Make it", skill=mine)
    assert "My own steps" in claude.requests[-1]["messages"][0]["content"]
    assert shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["skill"] == "Weekly report"
    claude.script = [[call("use_skill", name="nothing")], [say("Sorry")]]
    answer(shop, "Go")
    assert tool_results(claude)[0]["is_error"] is True


def slide(title="Title", show="nothing", sql="", text=()):
    return {"title": title, "show": show, "sql": sql, "text": list(text)}


def propose(claude, *slides):
    given = {"title": "Sales", "subtitle": "January", "slides": list(slides)}
    claude.script = [[call("propose_presentation", **given)], [say("Here it is.")]]


CITIES = 'SELECT city AS "City", sum(amount) AS "Euros" FROM shop.sales GROUP BY city ORDER BY 2 DESC'


def test_presentation(shop, claude):
    propose(
        claude,
        slide("{City} sells most: {Euros}", "bar", CITIES, ["Metz follows"]),
        slide("Per day", "line", "SELECT day, amount FROM shop.sales ORDER BY day"),
        slide("In total", "numbers", "SELECT sum(amount) AS total, count(*) AS sales FROM shop.sales"),
        slide("All", "table", "SELECT * FROM shop.sales ORDER BY day"),
        slide("Next", text=["Ask \x0bLyon"]),
    )
    chat, events = answer(shop, "Make a presentation")
    proposal = next(e for e in events if e["type"] == "presentation")
    assert proposal["slides"][0]["title"] == "Lyon sells most: 3,000"
    # Claude knows that it works, but not what is in it.
    assert "3,000" not in json.dumps(claude.requests) and "3000" not in json.dumps(claude.requests)
    question = shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["id"]
    made = shop.post(f"/api/shifu/questions/{question}/presentations/{proposal['id']}")
    assert made.status_code == 200, made.text
    deck = Presentation(io.BytesIO(made.content))
    pages = list(deck.slides)
    assert [page.shapes.title.text for page in pages] == [
        "Sales", "Lyon sells most: 3,000", "Per day", "In total", "All", "Next",
    ]  # fmt: skip
    chart = next(shape for shape in pages[1].shapes if shape.has_chart).chart
    assert chart.value_axis.minimum_scale == 0
    bars = chart.plots[0]
    assert list(bars.categories) == ["Lyon", "Metz"] and list(bars.series[0].values) == [3000, 1240.5]
    assert "GROUP BY city" in pages[1].notes_slide.notes_text_frame.text
    texts = [shape.text_frame.text for shape in pages[3].shapes if shape.has_text_frame]
    assert "4,240.50" in texts and "total" in texts
    file = zipfile.ZipFile(io.BytesIO(made.content))
    assert file.testzip() is None
    assert b"notesMasterIdLst" in file.read("ppt/presentation.xml")


def test_years_with_another_name(shop):
    def plain(query):
        reply = shop.post("/api/runs", json={"id": str(uuid.uuid4()), "sql": query}).json()
        assert reply["error"] is None, reply["error"]
        return [column.get("plain", False) for column in reply["columns"]]

    assert plain(
        """WITH y AS (SELECT year(day) AS a, 1950 AS b FROM shop.sales)
           SELECT min(a) AS first, max(a)::int AS last, count(*) AS n, max(b) AS b, sum(a) AS s FROM y"""
    ) == [True, True, False, False, False]
    # The same name for a year and for an amount.
    assert plain("SELECT 5 AS x UNION SELECT year(day) AS x FROM shop.sales") == [False]
    assert plain("SELECT x AS x FROM (SELECT 1 AS x)") == [False]


def test_years_are_not_amounts():
    def whole(name):
        return {"name": name, "type": "whole number"}

    for name in ("year", "Year", "release_year", "max(year)", "birthYear", "customer id"):
        assert shown("1950", whole(name)) == "1950", name
    for name in ("years", "paid", "Euros", "count(*)"):
        assert shown("1950", whole(name)) == "1,950", name
    result = {"columns": [whole("y"), whole("n")], "rows": [["1950", "1"], ["1954", "2"]], "more": False}
    page = {"title": "{y}", "text": [], "show": "line", "sql": "SELECT 1"}
    outline = Outline(title="Years", subtitle="", slides=[page])
    deck = Presentation(io.BytesIO(build(outline, [result], [[]])))
    chart = next(shape for shape in deck.slides[1].shapes if shape.has_chart).chart
    assert list(chart.plots[0].categories) == ["1950", "1954"]


def test_presentation_is_corrected_before_it_is_shown(shop, person, claude):
    make_schema(shop, "salaries")
    make_table(shop, "salaries", "pay", SALES)
    propose(
        claude,
        slide("Chart", "bar", "SELECT city, day FROM shop.sales"),
        slide("Many", "table", "SELECT 1, 2, 3, 4, 5, 6, 7"),
        slide("{nothing}", "numbers", "SELECT 1 AS one"),
        slide("No query", "numbers"),
        slide("Change", "table", "DROP TABLE shop.sales"),
        slide("Outside", "table", "SELECT * FROM salaries.pay"),
        slide("Parameter", "table", "SELECT * FROM shop.sales WHERE city = $city"),
    )
    _, events = answer(shop, "Go", tables=[["shop", "sales"]])
    assert not [e for e in events if e["type"] == "presentation"]
    told = tool_results(claude)[0]
    assert told["is_error"] is True
    assert [f"Slide {n}:" in told["content"] for n in range(1, 8)] == [True] * 7


def test_presentation_needs_the_rights_of_the_moment(shop, person, claude):
    propose(claude, slide("Cities", "bar", CITIES))
    chat, events = answer(shop, "Go")
    question = shop.get(f"/api/shifu/chats/{chat}").json()["questions"][0]["id"]
    path = f"/api/shifu/questions/{question}/presentations/{events[0]['id']}"
    assert person("vi", "viewer").post(path).status_code == 404
    shop.delete("/api/schemas/shop/tables/sales")
    gone = shop.post(path)
    assert gone.status_code == 409 and gone.json()["detail"].startswith("Slide 1:")
