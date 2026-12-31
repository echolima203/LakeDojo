"""Runs users' SQL, one engine for everyone, and stops what takes too long."""

import contextlib
import hashlib
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Callable

import duckdb

from . import ai_query
from .lake import Lake, LakeError, friendly_type, quote
from .outside import OutsideTable, query_for
from .remote import Remote
from .remote_base import NoRows, RemoteError, Session
from .statement import REMOTE_FUNCTIONS, Statement, View, is_plain

MAX_ROWS = 1000
MAX_CELL = 5000
MAX_RUNNING = 8
MAX_RUNNING_PER_USER = 3
WRITE_ATTEMPTS = 3

# The connection and the query are fixed texts, so by now this finds the rows that were fetched.
REMOTE_QUERY = """CREATE OR REPLACE TEMP MACRO {}(connection, query) AS TABLE
    FROM query_table('remote_' || md5(connection || chr(10) || query))"""

log = logging.getLogger("lakedojo")


class Stopped(Exception):
    """The user stopped this run."""


class TooBusy(Exception):
    pass


class DataError(LakeError):
    """The message can quote a value from a table."""


class _Run:
    def __init__(self, user_id: int, minutes: float, for_job: bool = False) -> None:
        self.user_id, self.minutes, self.for_job = user_id, minutes, for_job
        self.cursor: duckdb.DuckDBPyConnection | None = None
        self.remote: Session | None = None
        self.stopped_by: str | None = None
        self.finished = threading.Event()
        self.started = time.monotonic()

    def stop(self, reason: str) -> None:
        self.stopped_by = self.stopped_by or reason
        # An interrupt does nothing between two statements, so repeat it.
        while not self.finished.wait(0.1):
            if remote := self.remote:
                remote.cancel()
            if self.cursor:
                self.cursor.interrupt()


Take = Callable[[duckdb.DuckDBPyRelation, _Run, Callable[[], None]], dict]
"""Gets the rows, the run, whose `remote` is stopped along with it, and what raises when it was stopped."""


class Runner:
    def __init__(self, lake: Lake) -> None:
        self.lake = lake
        self.minutes = float(os.environ.get("LAKEDOJO_QUERY_MINUTES", "10"))
        self.job_minutes = float(os.environ.get("LAKEDOJO_JOB_HOURS", "24")) * 60
        self._runs: dict[uuid.UUID, _Run] = {}
        self._scripts: dict[uuid.UUID, dict] = {}
        self._lock = threading.Lock()

    def stop(self, run_id: uuid.UUID, user_id: int) -> bool:
        with self._lock:
            run, script = self._runs.get(run_id), self._scripts.get(run_id)
            if script and script["user"] == user_id:
                script["stopped"] = True
                if not run:
                    return True
        if not run or run.user_id != user_id:
            return False
        threading.Thread(target=run.stop, args=["user"], daemon=True).start()
        return True

    @contextlib.contextmanager
    def script(self, run_id: uuid.UUID, user_id: int):
        """Around several statements with one id. Gives a function that says whether the person stopped
        them, also in the moment between two."""
        with self._lock:
            script = self._scripts[run_id] = {"user": user_id, "stopped": False}
        try:
            yield lambda: script["stopped"]
        finally:
            with self._lock:
                self._scripts.pop(run_id, None)

    def running(self) -> list[dict]:
        with self._lock:
            runs = list(self._runs.items())
        now = time.monotonic()
        return [
            {"id": run_id, "user": run.user_id, "seconds": now - run.started, "for_job": run.for_job}
            for run_id, run in runs
        ]

    def stop_all_of(self, user_id: int) -> None:
        """When the person's rights became smaller while it ran."""
        with self._lock:
            runs = [run for run in self._runs.values() if run.user_id == user_id]
        for run in runs:
            threading.Thread(target=run.stop, args=["rights"], daemon=True).start()

    def stop_for_admin(self, run_id: uuid.UUID) -> bool:
        with self._lock:
            run = self._runs.get(run_id)
        if run:
            threading.Thread(target=run.stop, args=["admin"], daemon=True).start()
        return run is not None

    def close(self, seconds: float = 30) -> None:
        """Stops everything and waits for it."""
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            threading.Thread(target=run.stop, args=["user"], daemon=True).start()
        until = time.monotonic() + seconds
        while self._runs and time.monotonic() < until:
            time.sleep(0.1)
        if self._runs:
            raise LakeError("Some queries could not be stopped.")

    def run(
        self,
        run_id: uuid.UUID,
        user_id: int,
        statement: Statement,
        keep: int = 0,
        for_job: bool = False,
        remotes: dict[str, Remote] | None = None,
        values: dict[str, str | None] | None = None,
        minutes: float | None = None,
        asking: ai_query.Asking | None = None,
        take: Take | None = None,
    ) -> dict:
        """With `keep`, "data" in the result holds that many rows of a SELECT, for Python.
        `take` gets all rows of a SELECT, and what it returns is the result.
        `minutes` is only for what needs another limit than the usual one."""
        run = _Run(user_id, minutes or self.minutes, for_job)
        if asking:
            asking.stopped = lambda: run.stopped_by is not None
        with self._lock:
            # Jobs have a limit of their own, so people and jobs never have to wait for each other.
            busy = [other for other in self._runs.values() if not other.for_job]
            mine = sum(other.user_id == user_id for other in busy)
            if not for_job and mine >= MAX_RUNNING_PER_USER:
                raise TooBusy(f"You already have {mine} queries running. Stop one or wait for it to finish.")
            if not for_job and len(busy) >= MAX_RUNNING:
                raise TooBusy("Too many queries are running. Try again in a moment.")
            self._runs[run_id] = run
        clock = threading.Timer(run.minutes * 60, run.stop, ["clock"])
        clock.daemon = True
        clock.start()
        try:
            with self.lake.cursor(for_user_sql=True) as run.cursor:
                return self._execute(run, statement, keep, remotes or {}, values or {}, asking, take)
        except duckdb.InterruptException:
            raise self._why_stopped(run) from None
        except RemoteError as error:
            raise (self._why_stopped(run) if run.stopped_by else DataError(str(error))) from error
        except duckdb.Error as error:
            if statement.asks and run.stopped_by:
                raise self._why_stopped(run) from None
            if asking and asking.problem:
                raise asking.problem from None
            raise explain(error) from error
        finally:
            run.finished.set()
            clock.cancel()
            with self._lock:
                del self._runs[run_id]

    def try_out(self, statement: Statement) -> None:
        """Finds the mistakes in a change without making it."""
        with self.lake.cursor(for_user_sql=True) as con:
            con.execute(f"USE lake.{quote(statement.schema or statement.target[0])}")
            _stand_ins(con, statement)
            try:
                con.execute(f"EXPLAIN {statement.sql}").fetchall()
            except duckdb.Error as error:
                raise explain(error) from error

    def columns(self, statement: Statement) -> list[dict]:
        """What a SELECT from the person's own tables would give, without running it."""
        with self.lake.cursor(for_user_sql=True) as con:
            try:
                _stand_ins(con, statement)
                if statement.reads:
                    con.execute(f"USE lake.{quote(min(statement.reads)[0])}")
                found = con.execute(f"DESCRIBE {statement.sql}").fetchall()
            except duckdb.Error as error:
                raise explain(error) from error
        return [{"name": name, "type": friendly_type(kind)} for name, kind, *_ in found]

    def _why_stopped(self, run: _Run) -> Exception:
        if run.stopped_by == "admin":
            return LakeError("An admin stopped this query.")
        if run.stopped_by == "rights":
            return LakeError("Stopped, because your rights changed while it ran.")
        if run.stopped_by == "clock":
            if run.minutes >= 120:
                return LakeError(f"Stopped, because it ran longer than {run.minutes / 60:g} hours.")
            more = " A job can run longer." if run.minutes < self.job_minutes else ""
            return LakeError(f"Stopped, because it ran longer than {run.minutes:g} minutes.{more}")
        return Stopped()

    def _execute(
        self,
        run: _Run,
        statement: Statement,
        keep: int,
        remotes: dict[str, Remote],
        values: dict[str, str | None],
        asking: ai_query.Asking | None,
        take: Take | None = None,
    ) -> dict:
        con = run.cursor
        if missing := sorted(statement.params - values.keys()):
            raise LakeError(f"${missing[0]} needs a value. Only the filters of a dashboard give one.")
        if statement.params and statement.kind != "select":
            raise LakeError("Values with a $ only work in a SELECT.")
        values = {name: values[name] for name in statement.params}
        if statement.kind == "copy":
            return self._copy(run, statement, remotes)
        _fill_facts(con, statement)
        for view in statement.views:
            self._open_view(run, view)
        self._fetch_all(run, statement, remotes)
        self._fill_places(run, statement, remotes, keep or MAX_ROWS + 1)
        if used := [statement.target] * bool(statement.target) + sorted(statement.reads):
            # Lets people write sales.orders instead of lake.sales.orders.
            con.execute(f"USE lake.{quote(statement.schema or used[0][0])}")
        if run.stopped_by:
            raise self._why_stopped(run)
        if asking:
            con.execute(ai_query.macro(asking))
            asking.count(lambda: _go_through(con, statement, keep or MAX_ROWS + 1, values))
        if take:

            def go_on() -> None:
                if run.stopped_by:
                    raise self._why_stopped(run)

            return take(con.sql(statement.sql), run, go_on)
        if statement.kind == "select":
            return self._select(con, statement, keep, values)
        if statement.kind == "explain":
            return _explain(con, statement)
        if statement.kind == "alter":
            return self._write(lambda: self._alter(con, statement.steps))
        if statement.kind == "make":
            return self._write(lambda: con.execute(statement.sql) and 0)
        if statement.kind == "replace":
            return self._write(lambda: self.lake.replace_table(con, *statement.target, statement.sql))
        return self._write(lambda: (con.execute(statement.sql).fetchone() or [None])[0])

    @staticmethod
    def _alter(con: duckdb.DuckDBPyConnection, steps: list[str]) -> None:
        """All of them or none."""
        con.execute("BEGIN")
        try:
            for step in steps:
                con.execute(step)
            con.execute("COMMIT")
        except duckdb.Error:
            with contextlib.suppress(duckdb.Error):
                con.execute("ROLLBACK")
            raise

    def _write(self, change: Callable[[], int | None]) -> dict:
        for attempt in range(1, WRITE_ATTEMPTS + 1):
            try:
                rows = change()
                break
            except duckdb.TransactionException as error:
                # Someone else changed the table first, and nothing of ours was saved.
                if "Conflict" not in str(error):
                    raise
                if attempt == WRITE_ATTEMPTS:
                    raise LakeError("Others are changing this table right now. Run it again.") from error
                time.sleep(0.2 * attempt)
        return {"columns": [], "rows": [], "row_count": rows, "more": False}

    def _copy(self, run: _Run, statement: Statement, remotes: dict[str, Remote]) -> dict:
        """Copies what is new or changed since the last copy, or everything when there is none yet."""
        con, target = run.cursor, statement.target
        [(name, query)] = statement.remote
        if not remotes[name].is_database and remotes[name].kind != "rest":
            raise LakeError(f"COPY INTO needs a database, and {name} has files. Use CREATE OR REPLACE TABLE.")
        since = None
        if target[1] in self.lake.tables(target[0]):
            since = self.lake.newest(con, *target, statement.new_by)
        try:
            try:
                self._fetch(run, remotes[name], query, "copied_rows", since)
            except NoRows:
                if not since:
                    raise
                return {"columns": [], "rows": [], "row_count": 0, "more": False}
            if run.stopped_by:
                raise self._why_stopped(run)
            return self._write(
                lambda: self.lake.merge_rows(con, *target, "copied_rows", statement.new_by, statement.key)
            )
        finally:
            with contextlib.suppress(duckdb.Error):
                con.execute("DROP TABLE IF EXISTS temp.copied_rows")

    def _open_view(self, run: _Run, view: View) -> None:
        """Makes what stands for a view. It gets what it needs with the rights of the view's maker."""
        con, place = run.cursor, f"temp.main.{quote(view.place)}"
        names = f" ({', '.join(map(quote, view.names))})" if view.names else ""
        try:
            self._fetch_all(run, view.statement, view.remotes)
            self._fill_places(run, view.statement, view.remotes, MAX_ROWS + 1)
            con.execute(f"USE lake.{quote(view.path.split('.')[0])}")
            if not view.closed:
                con.execute(f"CREATE OR REPLACE TEMP VIEW {place}{names} AS {view.statement.sql}")
                return
            # As a view, a condition around it could run on rows that it leaves out, and show them in
            # an error. So for this person it is worked out first.
            inside = f"temp.main.{quote(view.place + '_inside')}"
            con.execute(f"CREATE OR REPLACE TEMP VIEW {inside}{names} AS {view.statement.sql}")
            con.execute(f"CREATE OR REPLACE TEMP TABLE {place} AS FROM {inside}")
        except duckdb.InterruptException:
            raise
        except (duckdb.Error, LakeError) as error:
            if run.stopped_by:
                raise self._why_stopped(run) from None
            if view.closed:
                log.warning("The view %s failed", view.path, exc_info=error)
                raise LakeError(
                    f"The view {view.path} doesn't work right now. Ask {view.maker}, who made it."
                ) from None
            problem = explain(error) if isinstance(error, duckdb.Error) else error
            raise DataError(f"In the view {view.path}: {problem}") from error

    def _fetch_all(self, run: _Run, statement: Statement, remotes: dict[str, Remote]) -> None:
        for name, query in sorted(statement.remote):
            self._fetch(run, remotes[name], query)
        if statement.remote:
            for function in REMOTE_FUNCTIONS:
                run.cursor.execute(REMOTE_QUERY.format(function))

    def _fetch(
        self, run: _Run, remote: Remote, query: str, place: str = "", since: tuple | None = None
    ) -> None:
        """Puts the result of a query on another database in the place where remote_query looks."""
        place = quote(place or "remote_" + hashlib.md5(f"{remote.name}\n{query}".encode()).hexdigest())
        with remote.open(run.minutes) as run.remote:
            try:
                if since:
                    query = run.remote.since(query, *since)
                self._keep(run, query, place)
            finally:
                run.remote = None

    def _keep(self, run: _Run, query: str, place: str) -> None:
        """Reads from the database that is open now, into a temporary table."""
        con = run.cursor
        for number, part in enumerate(run.remote.read(query)):
            if run.stopped_by:
                raise self._why_stopped(run)
            con.register("part", part)
            start = f"INSERT INTO {place}" if number else f"CREATE OR REPLACE TEMP TABLE {place} AS"
            con.execute(f"{start} FROM part")
            con.unregister("part")

    def _fill_places(self, run: _Run, statement: Statement, remotes: dict[str, Remote], shown: int) -> None:
        """Gets what the SQL needs of the tables that it reads as connection.schema.table."""
        con, waiting = run.cursor, {}
        for table in statement.outside:
            waiting.setdefault(table.connection, []).append(table)
        if waiting:
            utc = con.execute("SELECT current_setting('TimeZone')").fetchall()[0][0] in ("UTC", "Etc/UTC")
        for name, tables in sorted(waiting.items()):
            if remotes[name].kind == "rest":
                raise LakeError(f"{name} is a web API. Read it with remote_api('{name}', '/path').")
            if not remotes[name].is_database:
                raise LakeError(f"{name} has files. Read them with remote_files('{name}', '...').")
            done: dict[str, str] = {}
            with remotes[name].open(run.minutes) as run.remote:
                try:
                    for table in tables:
                        source, columns = find_table(run.remote, table)
                        query, counts = query_for(table, source, columns, run.remote.dialect, shown, utc)
                        place = f"temp.main.{quote(table.place)}"
                        if query in done:
                            con.execute(
                                f"CREATE OR REPLACE TEMP VIEW {quote(table.place)} AS FROM {done[query]}"
                            )
                            continue
                        self._keep(run, query, place)
                        if counts:
                            # Nobody looks at the columns, so any rows will do.
                            [(count,)] = con.execute(f"FROM {place}").fetchall()
                            rows = f"SELECT true AS x FROM range({count})"
                            con.execute(f"CREATE OR REPLACE TEMP TABLE {place} AS {rows}")
                        done[query] = place
                finally:
                    run.remote = None

    def _select(self, con: duckdb.DuckDBPyConnection, statement: Statement, keep: int, values: dict) -> dict:
        sql = statement.sql
        found = con.sql(sql, params=values) if values else con.sql(sql)
        columns = [
            {"name": name, "type": friendly_type(str(kind))}
            for name, kind in zip(found.columns, found.types, strict=True)
        ]
        for column in columns:
            # Only where the name doesn't show it, such as SELECT year AS first.
            if column["type"] == "whole number" and not is_plain(column["name"]):
                if is_plain(column["name"], statement.aliases):
                    column["plain"] = True
        data = None
        if keep:
            # Read it once, and show the page the same rows as Python gets.
            data = found.limit(keep).to_arrow_table()
            with self.lake.cursor() as separate:
                rows = as_text(separate.from_arrow(data))
        else:
            rows = as_text(found)
        more = len(rows) > MAX_ROWS
        rows = [list(row) for row in rows[:MAX_ROWS]]
        result = {"columns": columns, "rows": rows, "row_count": None if more else len(rows), "more": more}
        return result | {"data": data} if keep else result


def _go_through(con: duckdb.DuckDBPyConnection, statement: Statement, shown: int, values: dict) -> None:
    """Works everything out as the real run does, and throws it away."""
    if statement.kind == "select":
        found = con.sql(statement.sql, params=values) if values else con.sql(statement.sql)
        found = found.limit(shown)
    else:
        found = con.sql(statement.rows)
    for _ in found.to_arrow_reader(10_000):
        pass


def _explain(con: duckdb.DuckDBPyConnection, statement: Statement) -> dict:
    text = "\n".join(row[-1] for row in con.execute(statement.sql).fetchall())
    rows = [[line] for line in text.split("\n") if line.strip()][:MAX_ROWS]
    return {
        "columns": [{"name": "plan", "type": "text"}],
        "rows": rows,
        "row_count": len(rows),
        "more": False,
    }


def _fill_facts(con: duckdb.DuckDBPyConnection, statement: Statement) -> None:
    for part, rows in statement.facts.items():
        con.register("facts", rows)
        con.execute(f"CREATE OR REPLACE TEMP TABLE temp.main.{quote(f'information_{part}')} AS FROM facts")
        con.unregister("facts")


def _stand_ins(con: duckdb.DuckDBPyConnection, statement: Statement) -> None:
    """Empty tables with the columns of the views, where nothing has to run."""
    if statement.asks:
        con.execute(ai_query.macro(None))
    _fill_facts(con, statement)
    for view in statement.views:
        columns = ", ".join(f"{quote(one['name'])} {one['kind']}" for one in view.columns)
        con.execute(f"CREATE OR REPLACE TEMP TABLE temp.main.{quote(view.place)} ({columns})")


def find_table(session: Session, table: OutsideTable) -> tuple[str, list[dict]]:
    """The place and the columns of a table. Capitals only matter when there is a choice."""
    exact, problem = {"schema": table.schema, "name": table.name}, None
    # Many databases write names in capitals. This is much faster there than reading a long list.
    for one in (exact, {part: name.upper() for part, name in exact.items()}):
        try:
            if columns := session.columns(one):
                return session.place(one), columns
        except RemoteError as error:
            problem = problem or error
    try:
        same = [
            one
            for one in session.tables()
            if (one["schema"].lower(), one["name"].lower()) == (table.schema.lower(), table.name.lower())
        ]
    except RemoteError as error:
        raise problem or error from None
    if len(same) > 1:
        raise LakeError(f'Several tables are called {table.path}. Write the capitals too, between ".')
    if not same:
        raise LakeError(f"{table.path} does not exist, or its account can't read it.")
    return session.place(same[0]), session.columns(same[0])


def as_text(found: duckdb.DuckDBPyRelation) -> list[tuple]:
    """The first rows as text, because JavaScript would round large numbers."""
    cell = "CAST(COLUMNS(*) AS VARCHAR)"
    short = f"CASE WHEN length({cell}) > {MAX_CELL} THEN left({cell}, {MAX_CELL}) || '…' ELSE {cell} END"
    return found.limit(MAX_ROWS + 1).project(short).fetchall()


def explain(error: duckdb.Error) -> LakeError:
    """DuckDB's own message, when it is about the user's SQL and gives nothing away."""
    message = str(error)
    if "is not a valid Iceberg Type" in message:
        kind = re.search(r"Column type (.+?) is not", message)
        return LakeError(f"A table can't hold the type {kind[1]}. Convert it with CAST(... AS VARCHAR).")
    if isinstance(error, duckdb.OutOfMemoryException):
        return LakeError("This needs more memory than there is. Read fewer rows or columns.")
    about_the_sql = (
        duckdb.BinderException,
        duckdb.CatalogException,
        duckdb.ConstraintException,
        duckdb.ConversionException,
        duckdb.InvalidInputException,
        duckdb.NotImplementedException,
        duckdb.OutOfRangeException,
        duckdb.ParserException,
        duckdb.SyntaxException,
        duckdb.TypeMismatchException,
    )
    if not isinstance(error, about_the_sql) or "://" in message:
        log.error("A query failed", exc_info=error)
        return LakeError("This query failed because of a problem on the server. The log has the details.")
    if "Table with name" in message:
        # DuckDB suggests similar names, also from schemas this person can't see.
        name = re.search(r'Table with name "?([^"\s]+)"?', message)
        exists = "already exists" in message
        return LakeError(f"The table {name[1]} {'already exists' if exists else 'does not exist'}.")
    about_the_data = (
        duckdb.ConstraintException,
        duckdb.ConversionException,
        duckdb.InvalidInputException,
        duckdb.OutOfRangeException,
    )
    kind = DataError if isinstance(error, about_the_data) else LakeError
    return kind(re.sub(r"^[A-Z][\w ]* Error: ", "", message).strip())
