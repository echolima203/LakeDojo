import hashlib
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from lakedojo import samples
from lakedojo.samples import SAMPLES

CSV = b"species,island,body_mass_g\nAdelie,Dream,3700\nGentoo,Biscoe,NA\n"


@pytest.fixture
def penguins(monkeypatch):
    """Serves a small file instead of the real one. Returns a way to change the sample."""

    class Files(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/ok.csv" else 404)
            self.end_headers()
            self.wfile.write(CSV)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def change(path="/ok.csv", content=CSV):
        good = hashlib.sha256(content).hexdigest()
        monkeypatch.setitem(SAMPLES, "penguins", replace(SAMPLES["penguins"], url=home + path, sha256=good))

    change()
    yield change
    server.shutdown()
    server.server_close()


def test_one_click(admin, penguins):
    shown = {sample["id"]: sample for sample in admin.get("/api/samples").json()}
    assert "sha256" not in shown["penguins"] and shown["co2"]["license"] == "CC BY 4.0"
    reply = admin.post("/api/samples/penguins", json={})
    assert reply.status_code == 201, reply.text
    assert reply.json() == {"schema": "samples", "name": "penguins", "row_count": 2}
    table = admin.get("/api/schemas/samples/tables/penguins").json()
    assert table["rows"] == [["Adelie", "Dream", "3700"], ["Gentoo", "Biscoe", None]]
    assert table["columns"][2]["type"] == "whole number"
    assert "License: CC0" in table["description"]
    assert admin.post("/api/samples/penguins", json={}).status_code == 409


def test_bad_downloads(admin, penguins, monkeypatch):
    penguins(content=b"something else")
    assert "not the one" in admin.post("/api/samples/penguins", json={}).json()["detail"]
    penguins(path="/gone.csv")
    assert admin.post("/api/samples/penguins", json={}).status_code == 502
    penguins()
    monkeypatch.setattr(samples, "MAX_BYTES", 5)
    assert admin.post("/api/samples/penguins", json={}).status_code == 502
    assert admin.get("/api/schemas/samples").json()["tables"] == []
    assert admin.post("/api/samples/nothing", json={}).status_code == 404


def test_rights(admin, penguins, person):
    ed, vic = person("ed", "editor"), person("vic", "viewer")
    assert vic.post("/api/samples/penguins", json={}).status_code == 403
    admin.post("/api/schemas", json={"name": "sales", "everyone": "read"}).raise_for_status()
    assert ed.post("/api/samples/penguins", json={"schema_name": "sales"}).status_code == 403
    assert ed.post("/api/samples/penguins", json={"schema_name": "nothing"}).status_code == 404
    assert ed.post("/api/samples/penguins", json={}).status_code == 201
