import json

from lakedojo.notebook_import import read_notebook

NB = "application/vnd.databricks.v1+notebook"
CELL = "application/vnd.databricks.v1+cell"


def code(source: str, **about) -> dict:
    return {"cell_type": "code", "source": source.splitlines(keepends=True), "outputs": [{"x": "secret"}]} | {
        "metadata": about
    }


def databricks(*cells, language="python") -> str:
    return json.dumps({"cells": list(cells), "metadata": {NB: {"language": language}}, "nbformat": 4})


def cells_of(text: str):
    content, notes = read_notebook(text)
    made = json.loads(content)["cells"]
    return [(c["type"], c["source"], c["name"]) for c in made], notes


def test_from_databricks():
    cells, notes = cells_of(
        databricks(
            code("%md\n# Sales"),
            code("%sql\nSELECT * FROM main.shop.orders"),
            code("%sql SELECT 1", **{CELL: {"title": "One", "showTitle": True}}),
            code("%python\nprint(1)"),
            code("df = spark.table('shop.orders')\ndbutils.fs.ls('/')"),
            code("%scala\nval x = 1"),
            code("%sh ls"),
            code("%matplotlib inline"),
        )
    )
    assert cells == [
        ("text", "# Sales", ""),
        ("sql", "SELECT * FROM main.shop.orders", "df"),
        ("text", "### One", ""),
        ("sql", "SELECT 1", "df2"),
        ("python", "print(1)", ""),
        ("python", "df = spark.table('shop.orders')\ndbutils.fs.ls('/')", ""),
        ("text", "```\n%scala\nval x = 1\n```", ""),
        ("text", "```\n%sh ls\n```", ""),
        ("python", "%matplotlib inline", ""),
    ]
    assert len(notes) == 4 and "Scala, shell commands" in notes[0]


def test_from_a_sql_notebook_and_sqldf():
    cells, notes = cells_of(
        databricks(code("SELECT 1"), code("%python\n_sqldf.head()"), code("SELECT 2"), language="sql")
    )
    assert cells == [
        ("sql", "SELECT 1", "_sqldf"),
        ("python", "_sqldf.head()", ""),
        ("sql", "SELECT 2", "_sqldf"),
    ]
    assert notes == []


def test_from_source_files():
    text = """# Databricks notebook source
# MAGIC %md
# MAGIC # Title
# MAGIC
# MAGIC Text

# COMMAND ----------

# DBTITLE 1,Look
import pandas as pd
x = 1  # a comment

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT 1
"""
    expected = [
        ("text", "# Title\n\nText", ""),
        ("text", "### Look", ""),
        ("python", "import pandas as pd\nx = 1  # a comment", ""),
        ("sql", "SELECT 1", "df"),
    ]
    assert cells_of(text)[0] == expected
    assert cells_of(text.replace("\n", "\r\n"))[0][2:] == [
        ("python", "import pandas as pd\r\nx = 1  # a comment", ""),
        ("sql", "SELECT 1", "df"),
    ]
    parts = ["-- Databricks notebook source\nSELECT 1\n", "\n-- MAGIC %python\n-- MAGIC print(1)"]
    text = "\n-- COMMAND ----------\n".join(parts)
    assert cells_of(text)[0] == [("sql", "SELECT 1", "df"), ("python", "print(1)", "")]


def test_download_and_import_again(admin, person):
    chart = {"type": "map", "x": "", "y": [], "split": "", "lat": "", "lon": ""}
    cells = [
        {"id": "a", "type": "sql", "source": "SELECT 1 AS a", "name": "one", "chart": chart},
        {"id": "b", "type": "rust", "source": "1 + 1", "name": ""},
        {"id": "c", "type": "text", "source": "# %sql\nHi", "name": ""},
        {"id": "d", "type": "python", "source": "one", "name": ""},
    ]
    new = {"kind": "notebook", "name": "Été / 1", "content": json.dumps({"cells": cells})}
    made = admin.post("/api/items", json=new).json()
    file = admin.get(f"/api/items/{made['id']}/file")
    assert file.status_code == 200 and "%C3%89t%C3%A9%20%2F%201.ipynb" in file.headers["content-disposition"]
    again = admin.post("/api/notebooks/import", json={"name": "Again", "text": file.text})
    assert again.status_code == 201 and again.json()["notes"] == []
    saved = admin.get(f"/api/items/{again.json()['id']}").json()
    assert saved["name"] == "Again" and json.loads(saved["content"]) == {"cells": cells}
    assert person("ed", "editor").get(f"/api/items/{made['id']}/file").status_code == 404


def test_what_is_not_a_notebook(admin):
    for text in ("", "print(1)", "{}", '{"cells": 3}', "PK\x03\x04", '{"cells": []}', "[" * 5000):
        reply = admin.post("/api/notebooks/import", json={"name": "x", "text": text})
        assert reply.status_code == 422 and "notebook" in reply.json()["detail"], text[:20]
