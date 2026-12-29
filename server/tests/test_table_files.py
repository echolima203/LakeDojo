"""Excel, Parquet and JSON files that become a table. test_catalog.py has the CSV files."""

import io
import json
import zipfile
from datetime import date, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from xlsxwriter import Workbook

from .test_catalog import make_schema


def upload(client, content, name):
    return client.post("/api/uploads", params={"name": name}, content=content)


def create(client, preview, name="stuff", **more):
    body = {"upload_id": preview["upload_id"], "name": name, "columns": preview["columns"]} | more
    return client.post("/api/schemas/shop/tables", json=body)


def query(client, sql):
    import uuid

    return client.post("/api/runs", json={"id": str(uuid.uuid4()), "sql": sql}).json()["rows"]


def workbook(**sheets):
    file = io.BytesIO()
    with Workbook(file, {"default_date_format": "yyyy-mm-dd hh:mm"}) as book:
        for name, rows in sheets.items():
            sheet = book.add_worksheet(name)
            for y, row in enumerate(rows):
                for x, cell in enumerate(row):
                    if cell is not None:
                        sheet.write(y, x, cell)
    return file.getvalue()


@pytest.fixture
def shop(admin):
    make_schema(admin, "shop")
    return admin


def test_excel(shop):
    first = [
        [],
        ["Name", "Amount", "Price", "Day", "Moment", "Paid", "Code", "Name", None, "Empty"],
        ["Ada", 3, 1.5, date(2026, 1, 2), datetime(2026, 1, 2, 10, 30), True, "A1", "x", "loose", None],
        ["Zoé", 4, 2, date(2026, 1, 3), datetime(2026, 1, 3), False, 7, None, None, None],
    ]
    found = upload(shop, workbook(Sales=first, Cities=[["City"], ["Metz"], ["Lyon"]]), "sales.xlsx")
    assert found.status_code == 201, found.text
    preview = found.json()
    assert preview["sheets"] == ["Sales", "Cities"]
    assert [(c["name"], c["type"]) for c in preview["columns"]] == [
        ("Name", "text"), ("Amount", "whole number"), ("Price", "decimal number"), ("Day", "date"),
        ("Moment", "date and time"), ("Paid", "yes/no"), ("Code", "text"), ("Name_2", "text"),
        ("column_9", "text"), ("Empty", "text"),
    ]  # fmt: skip
    assert preview["rows"][1][:7] == ["Zoé", "4", "2.0", "2026-01-03", "2026-01-03 00:00:00", "false", "7"]
    assert create(shop, preview).json()["row_count"] == 2
    assert query(shop, 'SELECT sum("Amount"), max("Day") FROM shop.stuff') == [["7", "2026-01-03"]]

    # Another sheet of the same workbook.
    preview = upload(shop, workbook(Sales=first, Cities=[["City"], ["Metz"], ["Lyon"]]), "a.xlsx").json()
    path = f"/api/uploads/{preview['upload_id']}"
    assert shop.get(path, params={"sheet": "Nothing"}).status_code == 422
    preview |= shop.get(path, params={"sheet": "Cities"}).json()
    assert create(shop, preview, "cities", sheet="Cities").status_code == 201
    assert query(shop, "SELECT * FROM shop.cities ORDER BY 1") == [["Lyon"], ["Metz"]]


def test_excel_problems(shop):
    said = lambda content, name="a.xlsx": upload(shop, content, name).json()["detail"]  # noqa: E731
    assert "column names" in said(workbook(Empty=[]))
    assert "Is it an Excel workbook?" in said(b"PK\x03\x04nothing")
    word = io.BytesIO()
    with zipfile.ZipFile(word, "w") as packed:
        packed.writestr("word/document.xml", "<w/>")
    assert "Is it an Excel workbook?" in said(word.getvalue(), "letter.docx")
    # A changed type that doesn't fit is explained, and the upload stays for another try.
    preview = upload(shop, workbook(A=[["a"], ["x"], [1]]), "a.xlsx").json()
    right = preview["columns"]
    preview["columns"] = [{"name": "a", "type": "whole number"}]
    assert '"x" does not match' in create(shop, preview).json()["detail"]
    assert create(shop, preview | {"columns": right}).status_code == 201


def test_parquet(shop):
    file = io.BytesIO()
    table = pa.table(
        {
            "id": pa.array([1, 2], pa.uint32()),
            "at": pa.array([datetime(2026, 1, 1, 8)] * 2, pa.timestamp("ns")),
            "tags": [["a", "b"], []],
            "place": [{"city": "Metz"}, None],
            "price": pa.array([1, 2], pa.decimal128(9, 2)),
        }
    )
    pq.write_table(table, file)
    # What is in the file counts, not its name.
    preview = upload(shop, file.getvalue(), "data.bin").json()
    types = [c["type"] for c in preview["columns"]]
    assert types == ["whole number", "date and time", "text", "text", "decimal number"]
    assert create(shop, preview).json()["row_count"] == 2
    rows = query(shop, "SELECT tags, place, tags->>'$[1]' FROM shop.stuff ORDER BY id")
    assert rows == [['["a","b"]', '{"city":"Metz"}', "b"], ["[]", None, None]]
    assert "damaged" in upload(shop, b"PAR1 and nothing", "a.parquet").json()["detail"]


def test_json(shop):
    rows = [{"id": 1, "day": "2026-01-02", "place": {"city": "Metz"}}, {"id": 2, "extra": True}]
    for name, content in (
        ("a.json", json.dumps(rows)),
        ("a.jsonl", "\n".join(json.dumps(row) for row in rows)),
    ):
        preview = upload(shop, content.encode(), name).json()
        found = [(c["name"], c["type"]) for c in preview["columns"]]
        assert found == [("id", "whole number"), ("day", "date"), ("place", "text"), ("extra", "yes/no")]
        assert preview["rows"][0] == ["1", "2026-01-02", '{"city":"Metz"}', None]
    assert create(shop, preview).status_code == 201
    assert "list of objects" in upload(shop, b"{nothing", "a.json").json()["detail"]


def test_an_upload_belongs_to_one_person(shop, person):
    ed = person("ed", "editor")
    preview = upload(shop, workbook(A=[["a"], [1]]), "a.xlsx").json()
    assert ed.get(f"/api/uploads/{preview['upload_id']}", params={"sheet": "A"}).status_code == 404
