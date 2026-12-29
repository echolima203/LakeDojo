"""Plays the parts of a Databricks workspace that LakeDojo uses. DuckDB answers the queries."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import duckdb
import pyarrow as pa

TOKEN = "dapi-right"
NAMES = {
    pa.int32(): "INT",
    pa.int64(): "BIGINT",
    pa.int8(): "TINYINT",
    pa.float32(): "FLOAT",
    pa.float64(): "DOUBLE",
    pa.bool_(): "BOOLEAN",
    pa.date32(): "DATE",
    pa.binary(): "BINARY",
    pa.timestamp("us"): "TIMESTAMP_NTZ",
}

ABOUT_ORDERS = {
    "columns": [
        {"name": "id", "type_name": "LONG"},
        {"name": "changed", "type_name": "TIMESTAMP"},
        {"name": "tags", "type_name": "ARRAY"},
    ],
    "table_constraints": [
        {"foreign_key_constraint": {"child_columns": ["tags"]}},
        {"primary_key_constraint": {"name": "pk", "child_columns": ["id"]}},
    ],
}


def type_text(kind):
    if pa.types.is_decimal(kind):
        return f"DECIMAL({kind.precision},{kind.scale})"
    if pa.types.is_timestamp(kind) and kind.tz:
        return "TIMESTAMP"
    if pa.types.is_nested(kind):
        return "ARRAY<INT>"
    return NAMES.get(kind, "STRING")


class FakeDatabricks:
    def __init__(self):
        self.db = duckdb.connect()
        self.db.execute("SET TimeZone = 'Europe/Paris'")
        self.asked, self.statements, self.canceled = [], {}, []
        self.waits = 1
        """How often a query says that it still runs."""
        self.chunk = 2000
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                outer.asked.append(("GET", url.path))
                if url.path.startswith("/storage/"):
                    # The cloud's storage refuses a link that comes with a token.
                    if self.headers["authorization"]:
                        return self.reply(400, {})
                    _, _, number, chunk = url.path.split("/")
                    return self.reply(200, outer.statements[number]["parts"][int(chunk)])
                if not self.allowed():
                    return None
                if url.path == "/api/2.0/sql/warehouses/abc123":
                    return self.reply(200, {"id": "abc123", "state": "STOPPED"})
                if url.path.startswith("/api/2.0/sql/warehouses/"):
                    return self.reply(404, {"message": "SQL warehouse nope does not exist."})
                if url.path == "/api/2.1/unity-catalog/table-summaries":
                    return self.reply(*outer.tables(parse_qs(url.query)))
                if url.path == "/api/2.1/unity-catalog/tables/main.sales.orders":
                    return self.reply(200, ABOUT_ORDERS)
                if url.path.startswith("/api/2.1/unity-catalog/tables/main."):
                    return self.reply(*outer.about(url.path.rsplit("/", 1)[1].split(".")))
                if url.path.startswith("/api/2.0/sql/statements/"):
                    number, *rest = url.path.removeprefix("/api/2.0/sql/statements/").split("/")
                    if rest:
                        return self.reply(200, outer.links(number, int(rest[-1])))
                    return self.reply(200, outer.state(number))
                return self.reply(404, {"message": "No such API"})

            def do_POST(self):
                outer.asked.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers["content-length"] or 0)) or "{}")
                if not self.allowed():
                    return None
                if self.path.endswith("/cancel"):
                    outer.canceled.append(self.path.split("/")[-2])
                    return self.reply(200, {})
                return self.reply(200, outer.start(body))

            def allowed(self):
                if self.headers["authorization"] == f"Bearer {TOKEN}":
                    return True
                self.reply(401, {"error_code": 401, "message": "Credential was not sent"})
                return False

            def reply(self, status, body):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()

    def tables(self, asked):
        if asked["catalog_name"] != ["main"]:
            return 404, {"message": f"Catalog '{asked['catalog_name'][0]}' does not exist."}
        if "page_token" not in asked:
            return 200, {"next_page_token": "two"}
        names = [("sales.orders", "MANAGED"), ("sales.empty", "VIEW"), ("sales.kpis", "METRIC_VIEW")]
        names += [("information_schema.tables", "VIEW"), ("hr.odd`name", "EXTERNAL")]
        return 200, {"tables": [{"full_name": f"main.{name}", "table_type": kind} for name, kind in names]}

    def about(self, path):
        found = self.db.cursor().execute(
            """SELECT column_name, data_type FROM information_schema.columns
               WHERE table_schema = ? AND table_name = lower(?) ORDER BY ordinal_position""",
            path[1:],
        )
        names = {"BIGINT": "LONG", "INTEGER": "INT", "VARCHAR": "STRING", "TIMESTAMP": "TIMESTAMP_NTZ"}
        names |= {"TIMESTAMP WITH TIME ZONE": "TIMESTAMP"}
        columns = [
            {"name": name, "type_name": names.get(kind, kind.split("(")[0])}
            for name, kind in found.fetchall()
        ]
        if not columns:
            return 404, {"message": f"Table '{'.'.join(path)}' does not exist."}
        return 200, {"columns": columns}

    def start(self, body):
        assert (body["warehouse_id"], body["catalog"]) == ("abc123", "main")
        number = f"s{len(self.statements)}"
        made = self.statements[number] = {"left": self.waits, "sql": body["statement"], "parts": []}
        try:
            sql = body["statement"].replace("`main`.", "").replace("odd``name", 'odd""name').replace("`", '"')
            sql = sql.replace("TIMESTAMP '", "TIMESTAMPTZ '").replace("TIMESTAMP_NTZ '", "TIMESTAMP '")
            data = self.db.cursor().execute(sql).to_arrow_table()
        except duckdb.Error as error:
            made["error"] = f"[PARSE_SYNTAX_ERROR] {error}"
            return self.state(number)
        made["columns"] = [{"name": f.name, "type_text": type_text(f.type)} for f in data.schema]
        for start in range(0, len(data), self.chunk):
            sink = pa.BufferOutputStream()
            with pa.ipc.new_stream(sink, data.schema) as stream:
                stream.write_table(data.slice(start, self.chunk))
            made["parts"].append(sink.getvalue().to_pybytes())
        return self.state(number)

    def links(self, number, chunk):
        link = {
            "external_link": f"http://127.0.0.1:{self.port}/storage/{number}/{chunk}",
            "chunk_index": chunk,
        }
        if chunk + 1 < len(self.statements[number]["parts"]):
            link["next_chunk_index"] = chunk + 1
        return {"external_links": [link]}

    def state(self, number):
        made = self.statements[number]
        answer = {"statement_id": number}
        if made["left"]:
            made["left"] -= 1
            return answer | {"status": {"state": "PENDING"}}
        if "error" in made:
            return answer | {"status": {"state": "FAILED", "error": {"message": made["error"]}}}
        return answer | {
            "status": {"state": "SUCCEEDED"},
            "manifest": {"schema": {"columns": made["columns"]}, "truncated": False},
            "result": self.links(number, 0) if made["parts"] else {},
        }
