from .test_catalog import make_schema, make_table


def found(client):
    reply = client.get("/api/names")
    assert reply.status_code == 200, reply.text
    return {(one["kind"], one["name"], one.get("of")) for one in reply.json()}


def test_names_follow_access(admin, person):
    assert found(admin) == set()
    make_schema(admin)
    make_table(admin).raise_for_status()
    admin.post(
        "/api/schemas/sales/files", params={"filename": "list.csv"}, content=b"a\n1\n"
    ).raise_for_status()
    admin.post("/api/folders", json={"name": "Reports", "parent_id": None}).raise_for_status()
    query = admin.post("/api/items", json={"name": "Totals", "content": "SELECT 1"}).json()["id"]
    job = {"name": "Nightly", "steps": [query], "schedule": None, "zone": "Europe/Paris"}
    admin.post("/api/jobs", json=job).raise_for_status()
    owner = admin.get("/api/me").json()["name"]
    data = {("schema", "sales", None), ("table", "people", "sales"), ("file", "list.csv", "sales")}
    mine = {("folder", "Reports", None), ("query", "Totals", owner), ("job", "Nightly", None)}
    assert found(admin) == data | mine

    vic = person("vic", "viewer")
    assert found(vic) == set()
    admin.put("/api/schemas/sales/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert found(vic) == data
    admin.put(f"/api/items/{query}/access", json={"everyone": "read", "people": []}).raise_for_status()
    assert found(vic) == data | {("query", "Totals", owner)}
