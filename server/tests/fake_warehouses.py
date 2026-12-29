"""Plays the parts of Snowflake and BigQuery that LakeDojo uses. DuckDB answers the queries."""

import base64
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import duckdb
import pyarrow as pa


class _Fake:
    def __init__(self):
        self.db = duckdb.connect()
        self.db.execute("SET TimeZone = 'UTC'")
        self.asked, self.queries, self.canceled = [], {}, []
        self.waits, self.page = 1, 2000
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.answer()

            do_POST = do_GET

            def answer(self):
                url = urlsplit(self.path)
                raw = self.rfile.read(int(self.headers["content-length"] or 0)).decode()
                body = json.loads(raw) if raw.startswith("{") else parse_qs(raw)
                about = {key: values[0] for key, values in parse_qs(url.query).items()}
                outer.asked.append((self.command, url.path))
                status, reply = outer.reply(self.command, unquote(url.path), about, body, self.headers)
                data = json.dumps(reply).encode()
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

    def start(self, sql):
        """Runs it, and gives it an id."""
        number = f"q{len(self.queries)}"
        made = {"left": self.waits, "sql": sql}
        try:
            made["data"] = self.db.cursor().sql(self.translate(sql)).to_arrow_table()
        except duckdb.Error as error:
            made["error"] = str(error)
        self.queries[number] = made
        return number

    def rows(self, data, write):
        columns = [
            [None if value is None else write(kind, value) for value in column.to_pylist()]
            for kind, column in zip(data.schema.types, data.columns, strict=True)
        ]
        return [list(row) for row in zip(*columns, strict=True)]


def _micros(moment):
    moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


class FakeSnowflake(_Fake):
    TOKEN = "right-token"

    def translate(self, sql):
        sql = sql.replace('"SHOP".', "").replace(" +00:00'", "+00:00'")
        return re.sub("::TIMESTAMP_(NTZ|TZ)", lambda m: "::TIMESTAMP" + "TZ" * (m[1] == "TZ"), sql)

    def reply(self, method, path, about, body, headers):
        assert headers["x-snowflake-authorization-token-type"] == "PROGRAMMATIC_ACCESS_TOKEN"
        if headers["authorization"] != f"Bearer {self.TOKEN}":
            return 401, {"code": "390303", "message": "Invalid access token."}
        if method == "POST" and path == "/api/v2/statements":
            assert body["parameters"] == {"multi_statement_count": "1"} and about["async"] == "true"
            sql = body["statement"]
            if sql.startswith(("SHOW", "DESCRIBE")):
                return 200, self.shown(sql)
            assert (body["warehouse"], body["database"]) == ("SMALL", "SHOP")
            if self.several(sql):
                return 422, {
                    "message": "Actual statement count 2 did not match the desired statement count 1."
                }
            return 202, {"statementHandle": self.start(sql)}
        _, number, *rest = path.removeprefix("/api/v2").strip("/").split("/")
        if rest:
            self.canceled.append(number)
            return 200, {}
        query = self.queries[number]
        if query["left"]:
            query["left"] -= 1
            return 202, {"statementHandle": number}
        if "error" in query:
            return 422, {"message": f"SQL compilation error: {query['error']}", "statementHandle": number}
        return 200, self.part(number, query["data"], int(about.get("partition", 0)))

    def several(self, sql):
        try:
            return len(duckdb.extract_statements(self.translate(sql))) > 1
        except duckdb.Error:
            return False

    def part(self, number, data, part):
        rows = self.rows(data.slice(part * self.page, self.page), self.write)
        if part:
            return {"data": rows}
        count = max(1, -(-len(data) // self.page))
        types = [self.type(field) for field in data.schema]
        about = {"numRows": len(data), "partitionInfo": [{}] * count, "rowType": types}
        return {"statementHandle": number, "data": rows, "resultSetMetaData": about}

    @staticmethod
    def type(field):
        kind, about = field.type, {"name": field.name}
        if pa.types.is_integer(kind):
            return about | {"type": "fixed", "precision": 38, "scale": 0}
        if pa.types.is_decimal(kind):
            return about | {"type": "fixed", "precision": kind.precision, "scale": kind.scale}
        if pa.types.is_timestamp(kind):
            return about | {"type": "timestamp_tz" if kind.tz else "timestamp_ntz", "scale": 9}
        names = {pa.bool_(): "boolean", pa.date32(): "date", pa.float64(): "real", pa.binary(): "binary"}
        names |= {pa.time64("us"): "time"}
        return about | {"type": names.get(kind, "variant" if pa.types.is_nested(kind) else "text")}

    @staticmethod
    def write(kind, value):
        if pa.types.is_timestamp(kind):
            text = f"{_micros(value) / 1_000_000:.9f}"
            return f"{text} 1500" if kind.tz else text
        if pa.types.is_date32(kind):
            return str(value.toordinal() - 719163)
        if pa.types.is_time(kind):
            return f"{value.hour * 3600 + value.minute * 60 + value.second}.000000000"
        if isinstance(value, bytes):
            return value.hex().upper()
        if isinstance(value, bool):
            return str(value).lower()
        return json.dumps(value) if isinstance(value, (list, dict)) else str(value)

    def shown(self, sql):
        if sql == "SHOW WAREHOUSES":
            names, rows = ["name", "state"], [["SMALL", "SUSPENDED"], ["LARGE", "SUSPENDED"]]
        elif sql == "SHOW DATABASES":
            names, rows = ["created_on", "name"], [["0", "SHOP"], ["0", "OTHER"]]
        elif sql.startswith("SHOW OBJECTS"):
            assert sql == 'SHOW OBJECTS IN DATABASE "SHOP" LIMIT 10000'
            names = ["name", "schema_name", "kind"]
            found = self.db.cursor().execute(
                """SELECT table_name, table_schema, replace(table_type, 'BASE ', '')
                   FROM information_schema.tables"""
            )
            rows = [list(row) for row in found.fetchall()] + [["TABLES", "INFORMATION_SCHEMA", "VIEW"]]
        else:
            place = re.fullmatch(r'DESCRIBE TABLE "SHOP"\."(.+?)"\."(.+)"', sql)
            names = ["name", "type", "kind", "null?", "primary key"]
            kinds = {
                "BIGINT": "NUMBER(38,0)",
                "VARCHAR": "VARCHAR(16777216)",
                "TIMESTAMP": "TIMESTAMP_NTZ(9)",
            }
            kinds |= {"TIMESTAMP WITH TIME ZONE": "TIMESTAMP_TZ(9)"}
            found = self.db.cursor().execute(
                """SELECT column_name, data_type FROM information_schema.columns
                   WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position""",
                [place[1], place[2]],
            )
            rows = [
                [name, kinds.get(kind, kind), "COLUMN", "Y", "Y" if name == "ID" else "N"]
                for name, kind in found.fetchall()
            ]
        types = [{"name": name, "type": "text"} for name in names]
        about = {"numRows": len(rows), "rowType": types, "partitionInfo": [{}]}
        return {"statementHandle": "shown", "data": rows, "resultSetMetaData": about}


class FakeBigQuery(_Fake):
    def translate(self, sql):
        sql = sql.replace("`my-shop`.", "").replace("`", '"').replace("DATETIME '", "TIMESTAMP '")
        return re.sub(r"TIMESTAMP ('[^']*\+00:00')", r"TIMESTAMPTZ \1", sql)

    def reply(self, method, path, about, body, headers):
        if path == "/token":
            return 200, {"access_token": "from-google"}
        assert headers["authorization"] == "Bearer from-google"
        base = "/bigquery/v2/projects/my-shop/"
        if not path.startswith(base):
            return 403, {"error": {"message": "Access Denied: Project other: User does not have permission."}}
        match path.removeprefix(base).split("/"):
            case ["datasets"]:
                if "pageToken" not in about:
                    return 200, {"nextPageToken": "two"}
                names = self.db.cursor().execute(
                    "SELECT DISTINCT table_schema FROM information_schema.tables"
                )
                return 200, {
                    "datasets": [{"datasetReference": {"datasetId": n}} for (n,) in names.fetchall()]
                }
            case ["datasets", dataset, "tables"]:
                found = self.db.cursor().execute(
                    "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema = ?",
                    [dataset],
                )
                return 200, {
                    "tables": [
                        {"tableReference": {"tableId": name}, "type": kind.replace("BASE ", "")}
                        for name, kind in found.fetchall()
                    ]
                }
            case ["datasets", dataset, "tables", table]:
                try:
                    data = self.db.cursor().sql(f'FROM "{dataset}"."{table}" LIMIT 0').to_arrow_table()
                except duckdb.Error:
                    return 404, {"error": {"message": f"Not found: Table my-shop:{dataset}.{table}"}}
                keys = {"primaryKey": {"columns": ["id"]}}
                return 200, {"schema": self.schema_of(data), "tableConstraints": keys}
            case ["datasets", dataset, "tables", table, "data"]:
                assert about["formatOptions.useInt64Timestamp"] == "true"
                data = self.db.cursor().sql(f'FROM "{dataset}"."{table}" LIMIT {about["maxResults"]}')
                return 200, {"rows": self.packed(data.to_arrow_table())}
            case ["jobs"]:
                asked = body["configuration"]
                assert asked["dryRun"] and not asked["query"]["useLegacySql"]
                try:
                    found = duckdb.extract_statements(self.translate(asked["query"]["query"]))
                except duckdb.Error as error:
                    return 400, {"error": {"message": f"Syntax error: {error}"}}
                kind = found[0].type.name if len(found) == 1 else "SCRIPT"
                return 200, {"statistics": {"query": {"statementType": kind}}}
            case ["jobs", number, "cancel"]:
                assert about == {"location": "EU"}
                self.canceled.append(number)
                return 200, {}
            case ["queries"]:
                assert body["formatOptions"] == {"useInt64Timestamp": True}
                return self.result(self.start(body["query"]), 0)
            case ["queries", number]:
                assert about["location"] == "EU" and about["formatOptions.useInt64Timestamp"] == "true"
                return self.result(number, int(about.get("pageToken", 0)))

    def result(self, number, start):
        query, answer = self.queries[number], {"jobReference": {"jobId": number, "location": "EU"}}
        if query["left"]:
            query["left"] -= 1
            return 200, answer | {"jobComplete": False}
        if "error" in query:
            return 400, {"error": {"message": query["error"]}}
        data = query["data"]
        answer |= {"jobComplete": True, "schema": self.schema_of(data)}
        if start + self.page < len(data):
            answer["pageToken"] = str(start + self.page)
        rows = self.packed(data.slice(start, self.page))
        return 200, answer | ({"rows": rows} if rows else {})

    def packed(self, data):
        return [{"f": [{"v": value} for value in row]} for row in self.rows(data, self.write)]

    def schema_of(self, data):
        return {"fields": [self.field(field) for field in data.schema]}

    def field(self, field):
        kind, about = field.type, {"name": field.name, "mode": "NULLABLE"}
        if pa.types.is_list(kind):
            return self.field(pa.field(field.name, kind.value_type)) | {"mode": "REPEATED"}
        if pa.types.is_struct(kind):
            return about | {"type": "RECORD", "fields": [self.field(one) for one in kind.fields]}
        if pa.types.is_decimal(kind):
            return about | {"type": "NUMERIC"}
        if pa.types.is_timestamp(kind):
            return about | {"type": "TIMESTAMP" if kind.tz else "DATETIME"}
        names = {pa.bool_(): "BOOLEAN", pa.date32(): "DATE", pa.float64(): "FLOAT", pa.binary(): "BYTES"}
        names |= {pa.int64(): "INTEGER", pa.int32(): "INTEGER", pa.time64("us"): "TIME"}
        return about | {"type": names.get(kind, "STRING")}

    def write(self, kind, value):
        if value is None:
            return None
        if pa.types.is_list(kind):
            return [{"v": self.write(kind.value_type, one)} for one in value]
        if pa.types.is_struct(kind):
            return {"f": [{"v": self.write(one.type, value[one.name])} for one in kind.fields]}
        if pa.types.is_timestamp(kind):
            return str(_micros(value)) if kind.tz else value.isoformat()
        if isinstance(value, bytes):
            return base64.b64encode(value).decode()
        return str(value).lower() if isinstance(value, bool) else str(value)
