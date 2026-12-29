import json
from typing import get_args

import pytest

from lakedojo.charts import ChartType
from lakedojo.notebook_file import from_file, to_file

from .fake_claude import call, say
from .test_catalog import make_schema, make_table
from .test_shifu import SECRET, answer, set_up, tool_results

MAP = {"type": "map", "x": "country", "y": ["total"], "split": "", "lat": "", "lon": ""}


def test_a_dashboard_keeps_its_charts(admin):
    def save(**widget):
        content = {"widgets": [{"id": "a", "title": "T", "sql": "SELECT 1 AS a"} | widget], "filters": []}
        body = {"kind": "dashboard", "name": "D", "content": json.dumps(content), "folder_id": None}
        return admin.post("/api/items", json=body)

    for kind in get_args(ChartType):
        assert save(type=kind, lat="a", lon="b").status_code == 201, kind
    assert save(type="nothing").status_code == 422


def test_the_chart_of_a_cell_goes_along_to_git():
    cell = {"id": "a", "type": "sql", "source": "SELECT 1", "name": "r"}
    saved = json.dumps({"cells": [cell | {"chart": MAP}]})
    file = to_file(saved)
    assert json.loads(file)["cells"][0]["metadata"]["lakedojo"] == {"name": "r", "chart": MAP}
    assert json.loads(from_file(file)) == json.loads(saved)
    # Without a chart nothing changes in files that are already there.
    plain = to_file(json.dumps({"cells": [cell]}))
    assert "chart" not in plain and json.loads(from_file(plain)) == {"cells": [cell]}


@pytest.fixture
def shop(admin, claude):
    set_up(admin)
    make_schema(admin, "shop")
    make_table(admin, "shop", "orders", SECRET)
    return admin


def test_shifu_draws(shop, claude):
    query = "SELECT city AS country, 1 AS total FROM shop.orders"
    cell = {"id": "a", "type": "sql", "source": query, "name": "r"}
    new = {"cell": 1, "type": "sql", "result_name": "m", "source": query}
    claude.script = [
        [call("run_sql", title="Map", sql=query, chart=MAP)],
        [call("add_cell", **new, chart=MAP)],
        [call("change_cell", cell=1, source=query, chart=MAP | {"type": "donut"})],
        [call("run_sql", title="Wrong", sql=query, chart=MAP | {"type": "globe"})],
        [say("Here it is.")],
    ]
    _, events = answer(shop, "Draw a map", notebook={"cells": [cell | {"chart": MAP}]})
    shown = [e["chart"]["type"] for e in events if e.get("chart")]
    assert shown == ["map", "map", "donut"]
    assert 'chart="map"' in json.dumps(claude.requests[0]["messages"]).replace('\\"', '"')
    assert "This chart is not right" in tool_results(claude)[0]["content"]
