"""What Shifu gets to know about the page that a question was asked on.

The browser only sends the address of the page. What is on it is read here, with the rights
of the person who asks. A page they can't open is as unknown to Shifu as it is to them.
"""

import re
import uuid
from urllib.parse import unquote

from fastapi import HTTPException

from .alerts import find_alert
from .app_content import AppContent
from .catalog import find_schema
from .connections import find_connection
from .dashboard_content import Dashboard
from .jobs import find_run, show_job
from .lake import LakeError
from .remote import DATABASES, PAID
from .views import columns_of
from .workspace import find_item

MAX_SHOWN = 40_000
"""Characters. A dashboard can hold a lot of SQL."""


class Page:
    def __init__(self, title: str, lines: list[str]) -> None:
        self.title = title
        """What the chat shows with the question, such as "the job Every night"."""
        self.lines = lines


def _table(state, db, user, schema, name) -> Page:
    from .shifu import readable_tables  # it needs this file first

    if not (found := readable_tables(state, user, [(schema, name)])):
        raise HTTPException(404)
    table = found[0]
    about = [f"Description: {table['description']}"] if table["description"] else []
    columns = [f"  {c['name']} ({c['type']})" for c in columns_of(state, table["schema"], table["name"])]
    return Page(
        f"the {'view' if table['view'] else 'table'} {table['schema']}.{table['name']}",
        [*about, "Columns:", *columns],
    )


def _schema(state, db, user, name) -> Page:
    schema = find_schema(db, user, name, "read")
    about = [f"Description: {schema['description']}"] if schema["description"] else []
    return Page(f"the schema {schema['name']}", about)


def _dashboard(state, db, user, item_id) -> Page:
    item = find_item(db, user, int(item_id), "read", kind="dashboard")
    saved = db.execute("SELECT content FROM items WHERE id = %s", [item["id"]]).fetchone()
    content = Dashboard.model_validate_json(saved["content"])
    lines = [
        f"Filter {f.label or f.name}: {f.type}, in the SQL "
        + (f"${f.name}_from and ${f.name}_to" if f.type == "dates" else f"${f.name}")
        for f in content.filters
    ]
    for number, widget in enumerate(content.widgets, 1):
        lines += [f'<widget number="{number}" type="{widget.type}">', widget.title, widget.sql, "</widget>"]
    return Page(f"the dashboard {item['name']}", lines)


def _app(state, db, user, item_id) -> Page:
    item = find_item(db, user, int(item_id), "read", kind="app")
    saved = db.execute("SELECT content FROM items WHERE id = %s", [item["id"]]).fetchone()
    lines = ["Its files, as they were saved last:"]
    for file in AppContent.model_validate_json(saved["content"]).files:
        lines += [f'<file name="{file.name}">', file.text, "</file>"]
    lines.append("To change it, the person opens it with Edit. Beside that page you can propose changes.")
    return Page(f"the app {item['name']}", lines)


def _app_files(state, db, user, item_id) -> Page:
    """The files come with the question, because they can have changed since they were saved."""
    item = find_item(db, user, int(item_id), "read", kind="app")
    return Page(f"the app {item['name']}", ["The person has its files open here, to change them."])


def _job(state, db, user, job_id) -> Page:
    job = show_job(int(job_id), user, db)
    lines = [f"Schedule: {job['schedule'] or 'none, it only runs by hand'}, time zone {job['zone']}"]
    if job["paused"]:
        lines.append("The schedule is paused.")
    lines += [f"Step {n}: {step['name']}" for n, step in enumerate(job["steps"] or [], 1)]
    runs = db.execute(
        """SELECT status, error, created_at, seconds FROM job_runs
           WHERE job_id = %s ORDER BY created_at DESC LIMIT 10""",
        [job["id"]],
    ).fetchall()
    lines.append("Last runs, newest first:" if runs else "It has not run yet.")
    return Page(f"the job {job['name']}", lines + [_run_line(run) for run in runs])


def _job_run(state, db, user, job_id, run_id) -> Page:
    run = find_run(db, user, int(job_id), uuid.UUID(run_id))
    job = show_job(int(job_id), user, db)
    steps = db.execute(
        "SELECT kind, name, status, error, cells FROM job_run_steps WHERE run_id = %s ORDER BY position",
        [run["id"]],
    ).fetchall()
    lines = [_run_line(run)]
    for number, step in enumerate(steps, 1):
        what = "sending" if step["kind"] == "send" else f"the {step['kind']}"
        lines.append(f"Step {number}: {what} {step['name']}, {step['status']}")
        for cell in step["cells"]:
            if cell["status"] == "failed":
                lines += [f'<failed type="{cell["type"]}">', cell["source"], "</failed>"]
        if step["error"]:
            lines += ["<error>", step["error"], "</error>"]
    return Page(f"a run of the job {job['name']}", lines)


def _alert(state, db, user, alert_id) -> Page:
    alert = find_alert(db, user, int(alert_id))
    column = f"the column {alert['column']}" if alert["column"] else "the first column"
    lines = [
        f"It takes {column} of the first row and warns when that is {alert['compare']} {alert['threshold']}.",
        f"Schedule: {alert['schedule']}, time zone {alert['zone']}{', paused' if alert['paused'] else ''}",
        "<sql>", alert["sql"], "</sql>",
        f"State: {alert['state']}",
    ]  # fmt: skip
    if last := alert["last_check"]:
        lines += ["<error>", last["error"], "</error>"] if last["error"] else []
    return Page(f"the alert {alert['name']}", lines)


def _run_line(run: dict) -> str:
    time = f"{run['created_at']:%Y-%m-%d %H:%M} UTC"
    seconds = f", {run['seconds']:.1f} s" if run["seconds"] is not None else ""
    return f"- {time}: {run['status']}{seconds}{'. ' + run['error'] if run['error'] else ''}"


def _connection(state, db, user, name) -> Page:
    found = find_connection(db, user, name)
    if found["write_schemas"]:
        how = (
            f"It is only for sending tables to a {DATABASES[found['kind']]} database, into the schemas "
            f"{', '.join(found['write_schemas'])}. No SQL can read or write with it. The person makes a job "
            "on the Jobs page with the step to send a table: it replaces all rows, or updates and adds rows "
            "by a key. The table must already be there, with the same columns."
        )
    elif found["kind"] == "odoo":
        how = (
            f"It reads Odoo through its own interface. In any SQL, its models are the tables "
            f"{found['name']}.public.sale_order and so on, with the names of Odoo's own database, without a "
            "copy. A link such as partner_id has a second column with the name, partner_id_name. Odoo itself "
            "runs no SQL, so remote_query takes only a plain SELECT ... WHERE ... LIMIT on one table."
        )
    elif kind := DATABASES.get(found["kind"]):
        how = (
            f"It reads a {kind} database. In any SQL, its tables are {found['name']}.schema.table, without a "
            f"copy. remote_query('{found['name']}', '...') sends it a query in the language of {kind}."
        )
        if found["kind"] == "supabase":
            how += (
                " That is PostgreSQL. The schemas that Supabase made for itself, such as auth and storage, "
                "are not in the list of tables."
            )
        if found["kind"] in PAID:
            how += f" {PAID[found['kind']]} For a table that is used often, copying it once a day costs less."
    elif found["kind"] == "rest":
        how = (
            "It reads a web API that answers in JSON. You can't use it yourself. In SQL the person can read "
            f"it with remote_api('{found['name']}', '/orders?status=open'), and lines below the path say "
            "where the rows and the next pages are when that is not clear: rows: data.orders, "
            "next: meta.cursor as cursor, page: page or offset: offset."
        )
    else:
        how = (
            f"It reads CSV, JSON, Parquet and Excel files from a folder in the cloud. "
            "You can't see what is in it, or use it. In SQL the person can read it with "
            f"remote_files('{found['name']}', 'sales/*.csv'), with the path of a file or of many."
        )
    return Page(f"the connection {found['name']}", [how])


def _connected_table(state, db, user, name, schema, table) -> Page:
    find_connection(db, user, name)
    return Page(
        f"the table {table} in the schema {schema} of the connected database {name}",
        ["You can look up its columns with describe_tables."],
    )


# The addresses of the pages in web/src/main.tsx.
PAGES = {
    r"/catalog/([^/]+)/tables/([^/]+)": _table,
    r"/catalog/([^/]+)(?:/new-table)?": _schema,
    r"/dashboards/(\d{1,18})": _dashboard,
    r"/apps/(\d{1,18})": _app,
    r"/apps/(\d{1,18})/edit": _app_files,
    r"/jobs/(\d{1,18})": _job,
    r"/jobs/(\d{1,18})/runs/([0-9a-f-]{36})": _job_run,
    r"/alerts/(\d{1,18})": _alert,
    r"/connections/([^/]+)": _connection,
    r"/connected/([^/]+)": _connection,
    r"/connected/([^/]+)/tables/([^/]+)/([^/]+)": _connected_table,
}
LISTS = {
    "/": "the home page",
    "/workspace": "the workspace, with their queries, notebooks, dashboards and apps",
    "/catalog": "the catalog, with all schemas",
    "/metrics": "the agreed metrics, which you have in <metrics> when they can be used here",
    "/connections": "the list of connections",
    "/sql": "the SQL editor",
    "/notebooks": "the list of notebooks",
    "/dashboards": "the list of dashboards",
    "/apps": "the list of apps",
    "/jobs": "the list of jobs",
    "/alerts": "the list of alerts",
    "/notices": "their notifications",
    "/backups": "the backups of LakeDojo, where an admin makes them and puts them back",
    "/notifications": "the settings for email and channels",
    "/samples": "the sample data",
    "/tokens": "the API tokens",
    "/users": "the users",
    "/status": "the status of LakeDojo: its parts, the free space and what runs now, which an admin can stop",
    "/costs": "what Shifu costs",
}


def look_at(state, user: dict, path: str) -> Page | None:
    if "\x00" in unquote(path):
        return None
    if path in LISTS:
        return Page(LISTS[path], [])
    for pattern, read in PAGES.items():
        if match := re.fullmatch(pattern, path):
            try:
                with state.pool.connection() as db:
                    page = read(state, db, user, *map(unquote, match.groups()))
            except (HTTPException, LakeError, ValueError):
                return None
            text = "\n".join(page.lines)
            if len(text) > MAX_SHOWN:
                page.lines = [text[:MAX_SHOWN], "(The rest is left out, because it is very long.)"]
            return page
    return None
