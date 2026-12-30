"""Odoo: a small stand-in for its answers, and the real ones in odoo.yml, which are skipped without it."""

import json
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lakedojo import remote_odoo
from lakedojo.main import app

from .test_catalog import make_schema
from .test_connections import sql

ERP = {"name": "erp", "kind": "odoo", "host": "127.0.0.1", "encryption": "none", "database": ""}
ERP |= {"username": "reader@example.com", "password": "right-key"}
FIELDS = {
    "name": {"type": "char", "store": True},
    "partner_id": {"type": "many2one", "store": True},
    "amount": {"type": "monetary", "store": True},
    "count": {"type": "integer", "store": True},
    "write_date": {"type": "datetime", "store": True},
    "day": {"type": "date", "store": True},
    "paid": {"type": "boolean", "store": True},
    "tag_ids": {"type": "many2many", "store": True},
    "limit_of_company": {"type": "float", "store": False, "company_dependent": True},
    "line_ids": {"type": "one2many", "store": True},
    "picture": {"type": "binary", "store": True},
    "worked_out": {"type": "float", "store": False},
}


def order(number: int) -> dict:
    empty = number % 5 == 0
    return {
        "id": number,
        "name": False if empty else f"S{number:05}",
        "partner_id": False if empty else [number % 3 + 1, f"Partner {number % 3 + 1}"],
        "amount": 0.0 if empty else number * 1.25,
        "count": 0 if empty else number,
        "write_date": f"2026-01-{number % 28 + 1:02} 10:00:00",
        "day": False if empty else "2026-02-03",
        "paid": number % 2 == 0,
        "tag_ids": [1, 2] if number == 1 else [],
        "limit_of_company": 1.5,
    }


class FakeOdoo:
    """Speaks JSON-2. It looks at `id` in a domain and lets every other condition through, so the tests
    see whether LakeDojo checks the rows again."""

    def __init__(self, rows: int) -> None:
        self.rows, self.asked, self.before = [order(n) for n in range(1, rows + 1)], [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if outer.before:
                    return self.reply(*outer.before.pop(0))
                if self.headers["authorization"] != "Bearer right-key":
                    return self.reply(401, {"message": "Invalid apikey"})
                outer.asked.append((self.path.removeprefix("/json/2/"), body))
                self.reply(*outer.answer(*self.path.removeprefix("/json/2/").split("/"), body))

            def reply(self, status, body, headers=None):
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, model, method, body):
        if method == "context_get":
            return 200, {"lang": "fr_BE", "tz": "Europe/Brussels"}
        if method == "get_available_models":
            return 200, [{"model": name, "display_name": name} for name in ("sale.order", "res.partner")]
        if model != "sale.order":
            return 403, {"message": "You are not allowed to access\n 'Contact' records."}
        if method == "fields_get":
            return 200, FIELDS
        if method == "search_count":
            return 200, len(self.rows)
        after = max(
            [value for name, sign, value in _leaves(body["domain"]) if (name, sign) == ("id", ">")] or [0]
        )
        found = [row for row in self.rows if row["id"] > after][: body["limit"]]
        return 200, [{name: row[name] for name in body["fields"]} for row in found]

    def reads(self) -> list[dict]:
        return [body for path, body in self.asked if path.endswith("search_read")]


def _leaves(domain):
    return [one for one in domain if isinstance(one, list)]


@pytest.fixture
def fake():
    fake = FakeOdoo(5000)
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def connect(admin, **settings):
    with app.state.pool.connection() as db:
        db.execute("TRUNCATE connections CASCADE")
    return admin.post("/api/connections", json=ERP | settings)


@pytest.fixture
def erp(admin, fake):
    reply = connect(admin, port=fake.port)
    assert reply.status_code == 201, reply.text
    fake.asked.clear()
    return fake


def test_models_are_tables(admin, erp):
    tables = admin.get("/api/connections/erp/tables").json()
    assert [(t["schema"], t["name"]) for t in tables] == [("public", "res_partner"), ("public", "sale_order")]
    place = {"schema": "public", "table": "sale_order"}
    columns = admin.get("/api/connections/erp/columns", params=place).json()
    assert [(c["name"], c["type"], c["kind"]) for c in columns] == [
        ("id", "bigint", "number"), ("name", "varchar", "other"),
        ("partner_id", "bigint", "number"), ("partner_id_name", "varchar", "other"),
        ("amount", "double", "number"), ("count", "bigint", "number"),
        ("write_date", "timestamp", "time"), ("day", "date", "time"), ("paid", "boolean", "other"),
        ("tag_ids", "json", "other"), ("limit_of_company", "double", "number"),
    ]  # fmt: skip
    assert [c["name"] for c in columns if c["key"]] == ["id"]
    rows = admin.get("/api/connections/erp/preview", params=place).json()["rows"]
    assert len(rows) == 50
    assert rows[0] == [
        "1", "S00001", "2", "Partner 2", "1.25", "1", "2026-01-02 10:00:00", "2026-02-03", "false",
        "[1, 2]", "1.5",
    ]  # fmt: skip
    # What Odoo has nothing for is empty, but not a number or a yes or no.
    assert rows[4] == ["5", None, None, None, "0.0", "0", "2026-01-06 10:00:00", None, "false", "[]", "1.5"]


def test_all_rows_and_no_more_than_needed(admin, erp):
    assert sql(admin, "SELECT count(*) FROM erp.public.sale_order")["rows"] == [["5000"]]
    assert not erp.reads()
    done = sql(admin, "SELECT count(DISTINCT id), sum(count) FROM erp.public.sale_order")
    assert done["rows"] == [["5000", str(sum(row["count"] for row in erp.rows))]], done["error"]
    assert [read["fields"] for read in erp.reads()] == [["id", "count"]] * 3
    assert erp.reads()[0]["context"] == {"lang": "fr_BE", "active_test": False}
    assert erp.reads()[0]["load"] == "", "nobody asked for the names behind the links"
    erp.asked.clear()
    assert sql(admin, "SELECT partner_id_name FROM erp.public.sale_order LIMIT 2")["rows"] == [
        ["Partner 2"], ["Partner 3"],
    ]  # fmt: skip
    [read] = erp.reads()
    assert (read["limit"], read["fields"], "load" in read) == (2, ["id", "partner_id"], False)


def test_the_rows_are_checked_here_too(admin, erp):
    """This Odoo lets too many rows through."""
    done = sql(admin, "SELECT id FROM erp.public.sale_order WHERE name = 'S00777' LIMIT 1")
    assert done["rows"] == [["777"]], done["error"]
    assert erp.reads()[0]["domain"] == [["name", "in", ["S00777"]]]
    done = sql(
        admin,
        "SELECT * FROM remote_query('erp', 'SELECT id, name AS title FROM sale_order "
        "WHERE lower(name) LIKE ''s0499%'' LIMIT 3')",
    )
    assert done["rows"] == [["4991", "S04991"], ["4992", "S04992"], ["4993", "S04993"]], done["error"]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT sum(amount) FROM sale_order",
        "SELECT id FROM sale_order ORDER BY id",
        "SELECT id FROM sale_order GROUP BY id",
        "SELECT DISTINCT name FROM sale_order",
        "SELECT o.id FROM sale_order o JOIN res_partner p ON p.id = o.partner_id",
        "SELECT id FROM sale_order WHERE id IN (SELECT 1)",
        "SELECT id FROM sale_order LIMIT 3 OFFSET 1",
        "SELECT id FROM (SELECT count AS id FROM sale_order) WHERE id = 3",
        "SELECT * FROM (SELECT id FROM sale_order LIMIT 3)",
        "WITH a AS (SELECT 1) SELECT * FROM a",
        "SELECT 1",
        "SELECT 1; SELECT 2",
        "DELETE FROM sale_order",
        "SELECT * FROM read_text(''/etc/passwd'')",
    ],
)
def test_only_a_plain_select(admin, erp, query):
    done = sql(admin, f"SELECT * FROM remote_query('erp', '{query}')")
    assert "erp.public.sale_order in your own SQL" in done["error"]
    assert not erp.reads()


def test_only_what_is_new(admin, erp):
    make_schema(admin, "sales")
    copy = (
        "COPY INTO sales.orders FROM remote_query('erp', 'SELECT * FROM \"public\".\"sale_order\"') "
        "NEW ROWS BY write_date KEY id"
    )
    assert sql(admin, copy)["error"] is None
    erp.rows.append(order(5001) | {"write_date": "2026-01-28 10:30:00"})
    erp.asked.clear()
    assert sql(admin, copy)["error"] is None
    assert erp.reads()[0]["domain"] == [
        "|", ["write_date", ">=", "2026-01-28 09:50:00"], ["write_date", "=", False],
    ]  # fmt: skip
    assert sql(admin, "SELECT count(*), max(id) FROM sales.orders")["rows"] == [["5001", "5001"]]


def test_it_waits_and_says_what_is_wrong(admin, erp):
    query = "SELECT id FROM erp.public.sale_order LIMIT 1"
    erp.before = [(429, {}, {"retry-after": "0"}), (503, {}, {"retry-after": "0"})]
    assert sql(admin, query)["rows"] == [["1"]]
    assert sql(admin, "SELECT * FROM erp.public.res_partner")["error"] == (
        "erp: You are not allowed to access 'Contact' records."
    )
    assert "does not exist" in sql(admin, "SELECT * FROM erp.public.nothing")["error"]
    reply = connect(admin, port=erp.port, password="wrong")
    assert "doesn't accept this API key" in reply.json()["detail"] and "wrong" not in reply.text
    erp.before = [(301, {}, {"location": "https://erp.example.com/json/2/x"})]
    assert "https://erp.example.com. Enter that one" in connect(admin, port=erp.port).json()["detail"]
    erp.before = [(404, {}), (404, {})]
    assert "doesn't answer as Odoo does" in connect(admin, port=erp.port).json()["detail"]


def test_it_can_only_read():
    session = object.__new__(remote_odoo.Session)
    for method in ("write", "create", "unlink", "action_confirm"):
        with pytest.raises(ValueError, match="never calls"):
            session._ask("sale.order", method)


# The real ones


VERSIONS = {17: "odoo17", 18: "odoo18", 19: "odoo19", 20: "odoo20"}
MAKE_KEYS = """
import datetime
def key(user):
    keys = env["res.users.apikeys"].with_user(user).sudo()
    until = datetime.datetime.now() + datetime.timedelta(days=1)
    return keys._generate("rpc", "test", until) if {version} > 17 else keys._generate("rpc", "test")
users = env["res.users"]
groups = "group_ids" if "group_ids" in users._fields else "groups_id"
sales = users.search([("login", "=", "sales")]) or users.create({{
    "name": "Sales", "login": "sales", groups: [(6, 0, [env.ref("sales_team.group_sale_salesman").id])]}})
print("KEYS", key(env.ref("base.user_admin")), key(sales))
env.cr.commit()
"""


@pytest.fixture(scope="module", params=VERSIONS)
def real(request):
    version = request.param
    try:
        socket.create_connection(("127.0.0.1", 58000 + version), 1).close()
    except OSError:
        pytest.skip("tests/odoo.yml is not running")
    file = str(Path(__file__).parent / "odoo.yml")
    shell = ["odoo", "shell", "-d", f"shop{version}", "--no-http"]
    login = ["--db_host", "database", "-r", "odoo", "-w", "odoo"]
    said = subprocess.run(
        ["docker", "compose", "-f", file, "exec", "-T", VERSIONS[version], *shell, *login],
        input=MAKE_KEYS.format(version=version), capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    [line] = [line for line in said.splitlines() if "KEYS" in line]
    admin_key, sales_key = line.split("KEYS ")[1].split()
    return {"port": 58000 + version, "database": f"shop{version}"}, admin_key, sales_key


CONDITIONS = [
    "state = 'sale'", "state IN ('sale', 'cancel') AND amount_total > 500", "partner_id = 11 OR id < 4",
    "partner_id <> 11", "partner_id = 0", "user_id IS NULL", "user_id IS NOT NULL", "client_order_ref = ''",
    "client_order_ref IS NULL", "amount_tax = 0", "amount_tax <= 0 OR id > 15", "amount_total <> 0",
    "date_order >= '2026-01-01' AND date_order < TIMESTAMP '2100-01-01'", "validity_date > '2026-01-01'",
    "write_date = (SELECT max(write_date) FROM {t})", "NOT locked", "partner_id_name LIKE '%a%'",
]  # fmt: skip


def test_a_real_odoo(admin, real):
    settings, admin_key, sales_key = real
    reply = connect(admin, username="admin", password=admin_key, **settings)
    assert reply.status_code == 201, reply.text
    make_schema(admin, "sales")
    here, there = "sales.sale_order", "erp.public.sale_order"
    assert sql(admin, f"CREATE TABLE {here} AS FROM {there}")["error"] is None
    assert int(sql(admin, f"SELECT count(*) FROM {there}")["rows"][0][0]) >= 20
    for condition in CONDITIONS:
        query = f"SELECT id, name, amount_total FROM {{t}} WHERE {condition} ORDER BY id"
        ours, right = (sql(admin, query.replace("{t}", place)) for place in (there, here))
        assert ours["error"] is None and ours["rows"] == right["rows"], condition
    # A model with more rows than fit on a page.
    fields = "SELECT count(DISTINCT id), count(*) FROM erp.public.ir_model_fields WHERE id > 0"
    [[found, rows]] = sql(admin, fields)["rows"]
    assert found == rows and int(rows) > 5000
    assert [[rows]] == sql(admin, "SELECT count(*) FROM erp.public.ir_model_fields")["rows"]

    # Someone in sales sees fewer tables, and only their own orders.
    everything = {t["name"] for t in admin.get("/api/connections/erp/tables").json()}
    assert connect(admin, username="sales", password=sales_key, **settings).status_code == 201
    names = {t["name"] for t in admin.get("/api/connections/erp/tables").json()}
    assert "sale_order" in names and names < everything
    assert int(sql(admin, f"SELECT count(*) FROM {there}")["rows"][0][0]) < 20

    for wrong, why in (({"password": "no"}, "doesn't accept this"), ({"database": "no"}, 'no database "no"')):
        reply = connect(admin, **(settings | {"username": "admin", "password": admin_key} | wrong))
        assert reply.status_code == 422 and why in reply.json()["detail"]


def test_a_domain_is_well_formed():
    """Several conditions inside an OR need their own & in Odoo's notation."""
    parts = [[["a", "=", 1], ["b", "=", 2]], ["|", ["c", "<", 3], ["c", "=", False]], [["d", "=", 4]]]
    assert remote_odoo._any_of(parts) == [
        "|", "|", "&", ["a", "=", 1], ["b", "=", 2], "|", ["c", "<", 3], ["c", "=", False], ["d", "=", 4],
    ]  # fmt: skip
    assert remote_odoo._any_of([[["a", "=", 1]], None]) is None
