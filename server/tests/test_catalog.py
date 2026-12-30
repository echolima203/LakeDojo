from concurrent.futures import ThreadPoolExecutor

import pytest

from lakedojo.main import app

CSV = b"""id,Full name,joined,score,big,zip,ok
1,Ann,31/12/2025,1.5,9007199254740993,00123,true
2,"Bo, Jr",01/02/2026,,5,04567,false
"""


def make_schema(client, name="sales", **extra):
    reply = client.post("/api/schemas", json={"name": name, **extra})
    assert reply.status_code == 201, reply.text
    return reply.json()


def upload(client, content=CSV):
    return client.post("/api/uploads", content=content)


def make_table(client, schema="sales", name="people", content=CSV, **changes):
    preview = upload(client, content).json()
    body = {"upload_id": preview["upload_id"], "name": name, "columns": preview["columns"]} | changes
    return client.post(f"/api/schemas/{schema}/tables", json=body)


def names(client):
    return [schema["name"] for schema in client.get("/api/schemas").json()]


def test_csv_becomes_a_table(admin):
    make_schema(admin)
    preview = upload(admin).json()
    assert [c["type"] for c in preview["columns"]] == [
        "whole number", "text", "date", "decimal number", "whole number", "text", "yes/no",
    ]  # fmt: skip
    reply = make_table(admin, description="Everyone we know")
    assert reply.status_code == 201 and reply.json()["row_count"] == 2
    assert admin.get("/api/schemas/sales").json()["tables"] == [
        {"name": "people", "description": "Everyone we know"}
    ]
    table = admin.get("/api/schemas/sales/tables/people").json()
    assert table["row_count"] == 2
    assert table["columns"] == preview["columns"]
    assert table["rows"] == [
        ["1", "Ann", "2025-12-31", "1.5", "9007199254740993", "00123", "true"],
        ["2", "Bo, Jr", "2026-02-01", None, "5", "04567", "false"],
    ]


def test_columns_can_be_renamed_and_retyped(admin):
    make_schema(admin)
    columns = upload(admin).json()["columns"]
    columns[0]["type"] = "text"
    columns[1]["name"] = "odd \"name'; é"
    make_table(admin, columns=columns).raise_for_status()
    table = admin.get("/api/schemas/sales/tables/people").json()
    assert table["columns"] == columns
    assert table["rows"][0][:3] == ["1", "Ann", "2025-12-31"]


def test_mistakes_are_explained(admin):
    make_schema(admin)
    columns = upload(admin).json()["columns"]
    wrong = [{**c, "type": "whole number"} if c["name"] == "Full name" else c for c in columns]
    reply = make_table(admin, columns=wrong)
    assert reply.status_code == 422
    assert reply.json()["detail"] == 'Line 2: "Ann" in column "Full name" does not match the chosen type.'
    twice = [{**c, "name": "Same"} for c in columns]
    assert 'called "same"' in make_table(admin, columns=twice).json()["detail"]
    assert make_table(admin, columns=columns[:2]).status_code == 422
    assert make_table(admin, name="Bad Name").status_code == 422
    assert admin.get("/api/schemas/sales").json()["tables"] == []
    make_table(admin).raise_for_status()
    assert "already a table" in make_table(admin).json()["detail"]
    assert upload(admin, b"").status_code == 422
    assert (
        "UTF-8" in upload(admin, "naam,stad\nJos\u00e9,Li\u00e8ge\n".encode("latin-1") * 5).json()["detail"]
    )


def test_a_failed_attempt_can_be_corrected_without_a_new_upload(admin):
    make_schema(admin)
    preview = upload(admin).json()
    body = {"upload_id": preview["upload_id"], "name": "t", "columns": preview["columns"][:1]}
    assert admin.post("/api/schemas/sales/tables", json=body).status_code == 422
    body["columns"] = preview["columns"]
    assert admin.post("/api/schemas/sales/tables", json=body).status_code == 201
    assert admin.post("/api/schemas/sales/tables", json=body).status_code == 404


def test_people_without_rights_see_nothing(admin, person):
    make_schema(admin)
    make_table(admin).raise_for_status()
    file = admin.post("/api/schemas/sales/files", params={"filename": "a.txt"}, content=b"hi").json()
    for stranger in (person("eve", "editor"), person("val", "viewer")):
        assert names(stranger) == []
        for path in ("", "/access", "/tables/people", f"/files/{file['id']}"):
            assert stranger.get(f"/api/schemas/sales{path}").status_code == 404
        assert stranger.delete("/api/schemas/sales/tables/people").status_code == 404
        assert stranger.delete("/api/schemas/sales").status_code == 404
        assert (
            stranger.put("/api/schemas/sales/access", json={"everyone": "write", "people": []}).status_code
            == 404
        )


def test_access_levels(admin, person):
    make_schema(admin)
    make_table(admin).raise_for_status()
    eve, val = person("eve", "editor"), person("val", "viewer")

    def share(everyone=None, **people):
        ids = {"eve": eve.user_id, "val": val.user_id}
        rights = [{"user_id": ids[name], "level": level} for name, level in people.items()]
        reply = admin.put("/api/schemas/sales/access", json={"everyone": everyone, "people": rights})
        assert reply.status_code == 204

    share(eve="read")
    assert names(eve) == ["sales"] and names(val) == []
    assert eve.get("/api/schemas/sales/tables/people").json()["access"] == "read"
    assert make_table(eve, name="mine").status_code == 403
    assert eve.delete("/api/schemas/sales/tables/people").status_code == 403

    share(eve="write", val="write")
    assert make_table(eve, name="mine").status_code == 201
    assert eve.get("/api/schemas/sales/access").status_code == 403
    # A viewer never writes, whatever the schema says.
    assert names(val) == ["sales"] and upload(val).status_code == 403
    assert val.delete("/api/schemas/sales/tables/mine").status_code == 403
    assert val.post("/api/schemas/sales/files", params={"filename": "x"}, content=b"x").status_code == 403

    share(everyone="read")
    assert names(val) == ["sales"] and make_table(eve, name="more").status_code == 403
    share()
    assert names(eve) == names(val) == []


def test_owner_manages_their_own_schema(admin, person):
    eve, bob = person("eve", "editor"), person("bob", "editor")
    assert make_schema(eve, "mine")["access"] == "manage"
    assert names(bob) == [] and names(admin) == ["mine"]
    assert bob.post("/api/schemas", json={"name": "mine"}).status_code == 409
    rights = {"everyone": None, "people": [{"user_id": bob.user_id, "level": "write"}]}
    assert eve.put("/api/schemas/mine/access", json=rights).status_code == 204
    assert bob.put("/api/schemas/mine/access", json=rights).status_code == 403
    assert eve.get("/api/schemas/mine/access").json()["people"][0]["name"] == "Bob"
    # An owner who becomes a viewer can still look, but no longer change.
    admin.patch(f"/api/users/{eve.user_id}", json={"role": "viewer"})
    assert eve.get("/api/schemas").json()[0]["access"] == "read"


def test_uploads_belong_to_one_person(admin, person):
    make_schema(admin, everyone="write")
    preview = upload(admin).json()
    body = {"upload_id": preview["upload_id"], "name": "stolen", "columns": preview["columns"]}
    assert person("eve", "editor").post("/api/schemas/sales/tables", json=body).status_code == 404


def test_files(admin):
    make_schema(admin)
    url, content = "/api/schemas/sales/files", bytes(range(256)) * 5000
    name = "r\u00e9sum\u00e9 1.html"
    reply = admin.post(url, params={"filename": name}, content=content)
    assert reply.status_code == 201
    assert admin.post(url, params={"filename": name}, content=b"x").status_code == 409
    assert admin.post(url, params={"filename": "../x"}, content=b"x").status_code == 422
    listed = admin.get("/api/schemas/sales").json()["files"]
    assert [(f["name"], f["size"]) for f in listed] == [(name, len(content))]
    download = admin.get(f"{url}/{reply.json()['id']}")
    assert download.content == content
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["content-type"] == "application/octet-stream"
    assert admin.delete(f"{url}/{reply.json()['id']}").status_code == 204
    assert admin.get("/api/schemas/sales").json()["files"] == []


def test_only_empty_schemas_are_deleted(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    assert admin.delete("/api/schemas/sales").status_code == 409
    assert admin.delete("/api/schemas/sales/tables/people").status_code == 204
    assert admin.get("/api/schemas/sales/tables/people").status_code == 404
    # The table is in the trash, and would lose its place.
    assert admin.delete("/api/schemas/sales").status_code == 409
    thrown = admin.get("/api/trash").json()["tables"]
    admin.delete(f"/api/trash/tables/{thrown[0]['id']}").raise_for_status()
    assert admin.delete("/api/schemas/sales").status_code == 204
    assert names(admin) == []
    # The name can be used again.
    make_schema(admin)


def test_descriptions(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    admin.patch("/api/schemas/sales", json={"description": "All sales"})
    admin.patch("/api/schemas/sales/tables/people", json={"description": "New text"})
    schema = admin.get("/api/schemas/sales").json()
    assert schema["description"] == "All sales" and schema["tables"][0]["description"] == "New text"


def test_upload_limit(admin, monkeypatch):
    monkeypatch.setattr(app.state.uploads, "max_bytes", 10)
    before = set(app.state.uploads.folder.iterdir())
    assert upload(admin).status_code == 413
    assert set(app.state.uploads.folder.iterdir()) == before


@pytest.mark.parametrize("attempts", [6])
def test_many_tables_at_once(admin, attempts):
    make_schema(admin)
    with ThreadPoolExecutor(attempts) as pool:
        codes = list(pool.map(lambda i: make_table(admin, name=f"t{i}").status_code, range(attempts)))
    assert codes == [201] * attempts
    assert len(admin.get("/api/schemas/sales").json()["tables"]) == attempts


def test_reconnects_before_the_storage_sign_in_expires(admin):
    make_schema(admin)
    make_table(admin).raise_for_status()
    lake = app.state.lake
    old, opened = lake._engines[False]
    lake._engines[False] = (old, opened - 3600)
    assert admin.get("/api/schemas/sales/tables/people").json()["row_count"] == 2
    assert lake._engines[False][0] is not old
