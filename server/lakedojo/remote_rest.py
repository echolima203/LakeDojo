"""Reads from a web API that answers in JSON or CSV. It only sends GET requests.

The fields of a connection mean: database is the first part of every path, or nothing. username
says how to sign in, in one of these forms, and the password is the secret that goes with it:

    none
    bearer                              Authorization: Bearer SECRET
    header X-API-Key                    X-API-Key: SECRET
    query api_key                       ?api_key=SECRET
    basic NAME                          a name and a password
    oauth CLIENT_ID ADDRESS [SCOPE]     a token from this address, as a program

A "query" here is a path, and below it lines about where the rows and the next pages are, when
LakeDojo can't see that itself:

    /orders?updated_since={since}
    rows: result.orders
    next: result.cursor as cursor
"""

import email.utils
import json
import queue
import re
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import duckdb
import httpx2
import pyarrow as pa

from .lake import text
from .remote_base import BATCH, CONNECT_SECONDS, NoRows, RemoteError
from .remote_storage import make_engine, readable

if TYPE_CHECKING:
    from .remote import Remote

ERRORS = (httpx2.HTTPError, httpx2.InvalidURL, duckdb.Error, pa.ArrowException, OSError, ValueError)
MAX_PAGES = 20_000
MAX_ANSWER = 200_000_000
MAX_BYTES = 5_000_000_000
MAX_WAIT = 60
TRIES = 6
SINCE = "{since}"

HELP = (
    "Write a path, such as /orders?status=open. Below it, each on a line of its own, can stand: "
    "rows: data.orders, next: meta.cursor as cursor, page: page, offset: offset."
)
# Where services usually put a list, and the address of the next page.
LISTS = ("value", "data", "items", "results", "records", "rows", "entries", "objects", "content", "elements")
WRAPPERS = ("d", "data", "result", "response")
NEXT = (
    "@odata.nextLink", "odata.nextLink", "nextLink", "next", "next_page_url", "next_url", "nextPageUrl",
    "links.next", "_links.next", "paging.next", "pagination.next", "meta.next", "page.next",
    "d.__next", "nextRecordsUrl", "info.next",
)  # fmt: skip


@dataclass
class Ask:
    path: str
    rows: list[str] | None = None
    next: list[str] | None = None
    """Where the answer holds the address of the next page, or what goes into `parameter`."""
    parameter: str = ""
    count: str = ""
    """page or offset, for a number that LakeDojo counts itself."""
    start: int = 0


def understand(query: str) -> Ask:
    first, *more = query.strip().splitlines() or [""]
    path = first.strip()
    if re.match(r"\s*(select|with|from|get|post)\s", path, re.IGNORECASE):
        raise ValueError(HELP)
    ask = Ask("/" + path.removeprefix("/"))
    plain = unquote(ask.path.partition("?")[0])
    if plain.startswith("//") or "\\" in plain or "#" in ask.path or ".." in plain.split("/"):
        raise ValueError(HELP)
    for line in filter(None, map(str.strip, more)):
        name, _, value = (part.strip() for part in line.partition(":"))
        name = name.lower()
        if name == "rows" and value:
            ask.rows = [] if value == "." else value.split(".")
        elif name == "next" and (
            found := re.fullmatch(r"(\S+)(?:\s+as\s+([^\s&=?#]+))?", value, re.IGNORECASE)
        ):
            ask.next, ask.parameter = found[1].split("."), found[2] or ""
        elif name in ("page", "offset") and (
            found := re.fullmatch(r"([^\s&=?#]+)(?:\s+from\s+(\d{1,9}))?", value, re.IGNORECASE)
        ):
            ask.count, ask.parameter = name, found[1]
            ask.start = int(found[2]) if found[2] else int(name == "page")
        else:
            raise ValueError(f'"{line[:100]}" is not clear. {HELP}')
    return ask


class _Line:
    """The requests to one service. They never leave the part of it that the admin chose."""

    def __init__(self, remote: "Remote", seconds: float) -> None:
        scheme = "http" if remote.encryption == "none" else "https"
        usual = remote.port == (80 if scheme == "http" else 443)
        self.origin = f"{scheme}://{remote.host}" + ("" if usual else f":{remote.port}")
        self.base = "/" + remote.database.strip("/") if remote.database.strip("/") else ""
        self.stopped = threading.Event()
        self.until = time.monotonic() + seconds
        self.web = httpx2.Client(
            timeout=httpx2.Timeout(60, connect=CONNECT_SECONDS),
            headers={"Accept": "application/json, text/csv;q=0.8, */*;q=0.5", "User-Agent": "LakeDojo"},
        )
        self.parameters: dict[str, str] = {}
        self.secrets = [remote.password]
        self._sign_in(remote.username, remote.password)

    def _sign_in(self, how: str, secret: str) -> None:
        kind, _, more = how.strip().partition(" ")
        if kind == "bearer":
            self.web.headers["Authorization"] = f"Bearer {secret}"
        elif kind == "header" and more:
            self.web.headers[more.strip()] = secret
        elif kind == "query" and more:
            self.parameters[more.strip()] = secret
        elif kind == "basic" and more:
            self.web.auth = httpx2.BasicAuth(more.strip(), secret)
        elif kind == "oauth" and len(parts := more.split(maxsplit=2)) >= 2:
            self.oauth = (*parts, "")[:3]
            self._get_token(secret)
        elif kind != "none":
            raise ValueError("Choose how to sign in.")
        self._renew = (lambda: self._get_token(secret)) if kind == "oauth" else None

    def _get_token(self, secret: str) -> None:
        client, address, scope = self.oauth
        if urlsplit(address).scheme != "https" and self.origin.startswith("https"):
            raise ValueError("The address for the token must start with https://.")
        self.web.headers.pop("Authorization", None)
        form = {"grant_type": "client_credentials"} | ({"scope": scope} if scope else {})
        reply = self.web.post(address, data=form, auth=(client, secret))
        if reply.status_code in (400, 401):
            # Some services only look for the two in the form.
            form |= {"client_id": client, "client_secret": secret}
            reply = self.web.post(address, data=form)
        try:
            token = str(reply.json()["access_token"])
        except (ValueError, LookupError, TypeError):
            raise ValueError(f"No token for this client: {_problem(reply)}") from None
        self.secrets.append(token)
        self.web.headers["Authorization"] = f"Bearer {token}"

    def close(self) -> None:
        self.web.close()

    def address(self, path: str) -> str:
        return self.origin + self.base + path

    def follow(self, now: str, target: str) -> str:
        """The address of another page. The secret must not go to another server."""
        parts = urlsplit(urljoin(now, target))
        here = urlsplit(self.origin)
        same = parts.hostname == here.hostname and (
            (parts.scheme, _port(parts)) == (here.scheme, _port(here))
            # Behind a gateway a service often doesn't know that people reach it over https.
            or (parts.scheme, parts.port, here.scheme) == ("http", None, "https")
        )
        inside = unquote(parts.path)
        if not same or ".." in inside.split("/") or not f"{inside}/".startswith(f"{unquote(self.base)}/"):
            raise ValueError("The service points to an address outside this connection, so LakeDojo stops.")
        return urlunsplit((here.scheme, here.netloc, parts.path, parts.query, ""))

    def get(self, address: str) -> httpx2.Response:
        jumps = renewed = 0
        for attempt in range(1, TRIES + 5):
            self.check()
            asked = _with(address, self.parameters)
            try:
                reply = self._soon(asked)
            except httpx2.TransportError:
                if attempt >= 3:
                    raise
                self.wait(attempt)
                continue
            if reply.is_redirect and jumps < 5:
                jumps += 1
                address = self.follow(address, reply.headers.get("location", ""))
            elif reply.status_code == 401 and self._renew and not renewed:
                renewed = 1
                self._renew()
            elif reply.status_code in (429, 502, 503, 504) and attempt < TRIES:
                self.wait(_asked_wait(reply) or 2**attempt)
            else:
                return reply
        return reply

    def _soon(self, address: str) -> httpx2.Response:
        """Nothing ends a wait for a slow service, so it goes on elsewhere when someone stops this."""
        found: queue.SimpleQueue = queue.SimpleQueue()

        def work() -> None:
            try:
                found.put(self._read(address))
            except Exception as error:
                found.put(error)

        threading.Thread(target=work, daemon=True).start()
        while True:
            self.check()
            with suppress(queue.Empty):
                reply = found.get(timeout=0.2)
                if isinstance(reply, Exception):
                    raise reply
                return reply

    def _read(self, address: str) -> httpx2.Response:
        with self.web.stream("GET", address) as reply:
            parts, size = [], 0
            for part in reply.iter_bytes():
                self.check()
                size += len(part)
                if size > MAX_ANSWER:
                    raise ValueError("One answer is too large. Ask for fewer rows on each page.")
                parts.append(part)
        # The parts are already unpacked.
        kept = [(k, v) for k, v in reply.headers.multi_items() if k.lower() != "content-encoding"]
        return httpx2.Response(
            reply.status_code, headers=kept, content=b"".join(parts), request=reply.request
        )

    def wait(self, seconds: float) -> None:
        if seconds > MAX_WAIT or time.monotonic() + seconds > self.until:
            raise ValueError(f"The service asks to wait {seconds:.0f} seconds. Try again later.")
        self.stopped.wait(seconds)
        self.check()

    def check(self) -> None:
        if self.stopped.is_set():
            raise ValueError("stopped.")
        if time.monotonic() > self.until:
            raise ValueError("It took too long.")


def _port(parts) -> int:
    return parts.port or (443 if parts.scheme == "https" else 80)


def _with(address: str, parameters: dict[str, str]) -> str:
    """The same address with these parameters, in place of those with the same names."""
    if not parameters:
        return address
    parts = urlsplit(address)
    kept = [one for one in parts.query.split("&") if one and unquote(one.partition("=")[0]) not in parameters]
    return urlunsplit(parts._replace(query="&".join([*kept, urlencode(parameters, quote_via=quote)])))


def _asked_wait(reply: httpx2.Response) -> float:
    said = reply.headers.get("retry-after", "").strip()
    if said.isdecimal():
        return max(float(said), 0.5)
    try:
        return max(email.utils.parsedate_to_datetime(said).timestamp() - time.time(), 0.5)
    except (ValueError, TypeError, IndexError):
        return 0


def connect(remote: "Remote", minutes: float) -> "Session":
    line = None
    try:
        line = _Line(remote, minutes * 60)
        # Many services have nothing at this address, but a wrong secret often shows here already.
        reply = line.get(line.address("" if line.base else "/"))
        if reply.status_code == 401:
            raise ValueError(f"The service doesn't accept this sign-in: {_problem(reply)}")
    except ERRORS as error:
        if line:
            line.close()
        raise ConnectionError(_message(error, [remote.password])) from None
    return Session(remote.name, line)


class Session:
    def __init__(self, name: str, line: _Line) -> None:
        self.name, self.line = name, line
        self._folder = tempfile.TemporaryDirectory(prefix="lakedojo-")
        self.con = make_engine(self._folder.name)

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        self.con.close()
        self.line.close()
        self._folder.cleanup()

    def cancel(self) -> None:
        self.line.stopped.set()
        self.con.interrupt()

    def tables(self) -> list[dict]:
        return []  # A service doesn't tell which paths it has.

    def first_rows(self, table: dict, count: int) -> pa.Table:
        return pa.concat_tables(self.read(table["sql"], count))

    def since(self, query: str, column: str, value) -> str:
        """Every row comes when the path has no place for this. The key then sorts it out."""
        value = value.isoformat().replace("+00:00", "Z") if hasattr(value, "isoformat") else str(value)
        return query.replace(SINCE, quote(value, safe=""))

    def read(self, query: str, limit: int | None = None) -> Iterator[pa.Table]:
        try:
            file = Path(self._folder.name) / "answer"
            reader = self._collect(understand(query), file, limit)
            source = f"{reader}({text(str(file))}"
            source += (
                ", sample_size = 100000)"
                if reader == "read_csv"
                else (
                    f", format = 'newline_delimited', sample_size = -1, maximum_object_size = {MAX_ANSWER})"
                )
            )
            columns = self.con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()
            select = ", ".join(readable(name, kind) for name, kind, *_ in columns)
            sql = f"SELECT {select} FROM {source}" + (f" LIMIT {limit}" if limit else "")
            parts, empty = self.con.sql(sql).to_arrow_reader(BATCH), True
            for part in parts:
                empty = False
                yield pa.Table.from_batches([part])
            if empty:
                yield parts.schema.empty_table()
        except NoRows:
            raise NoRows(f"{self.name}: The answer has no rows.") from None
        except ERRORS as error:
            raise RemoteError(f"{self.name}: {_message(error, self.line.secrets)}") from error

    def _collect(self, ask: Ask, file: Path, limit: int | None) -> str:
        """Puts the rows of all pages into a file, and says which function reads it."""
        address, seen, count = self.line.address(_first(ask)), set(), 0
        before = None
        with file.open("w", encoding="utf-8") as out:
            for number in range(MAX_PAGES):
                if address in seen:
                    raise ValueError("The pages of this service go in a circle, so LakeDojo stops.")
                seen.add(address)
                reply = self.line.get(address)
                if number and ask.count and reply.status_code == 404:
                    break  # Some services say this after the last page.
                if reply.status_code >= 400:
                    raise ValueError(_problem(reply))
                if "csv" in reply.headers.get("content-type", "") and not number:
                    out.write(reply.text)
                    if not reply.text.strip():
                        raise NoRows
                    return "read_csv"
                answer = _json(reply)
                if ask.rows is None and answer is not None:
                    ask.rows = _find_rows(answer)
                rows = _rows(answer, ask.rows or [])
                if ask.count and rows and rows == before:
                    raise ValueError(
                        f'The service gives the same page again, so "{ask.parameter}" is not right.'
                    )
                before = rows
                for row in rows:
                    out.write(_flat(row) + "\n")
                count += len(rows)
                if limit and count >= limit:
                    break
                if out.tell() > MAX_BYTES:
                    raise ValueError("The answer is too large. Ask for a part of it.")
                address = self._next(ask, reply, answer, rows, address, count, number)
                if not address:
                    break
            else:
                raise ValueError(f"The answer has more than {MAX_PAGES:,} pages. Ask for a part of it.")
        if not count:
            raise NoRows
        return "read_json"

    def _next(self, ask, reply, answer, rows, now: str, count: int, number: int) -> str | None:
        if ask.count:
            step = ask.start + (number + 1 if ask.count == "page" else count)
            return _with(now, {ask.parameter: str(step)}) if rows else None
        if ask.next:
            if ask.next[0] == "last":
                found = _look(rows[-1], ask.next[1:]) if rows else None
            else:
                found = _look(answer, ask.next)
            if found in (None, "", False):
                return None
            if ask.parameter:
                return _with(now, {ask.parameter: str(found)})
        elif link := reply.links.get("next", {}).get("url"):
            found = link
        else:
            found = next(filter(None, map(lambda way: _address(_look(answer, way.split("."))), NEXT)), None)
        if isinstance(found, dict):
            found = _address(found)
        return self.line.follow(now, str(found)) if found else None


def _first(ask: Ask) -> str:
    path = ask.path
    if SINCE in path:
        # The first copy takes everything, so it leaves this parameter out.
        path, _, query = path.partition("?")
        if SINCE in path:
            raise ValueError("{since} must be the value of a parameter, as in /orders?updated_since={since}.")
        query = "&".join(one for one in query.split("&") if SINCE not in one)
        path += f"?{query}" if query else ""
    if ask.count and ask.parameter not in dict(parse_qsl(path.partition("?")[2])):
        path = _with(path, {ask.parameter: str(ask.start)})
    return path


def _json(reply: httpx2.Response):
    try:
        return json.loads(reply.content) if reply.content.strip() else None
    except ValueError:
        kind = reply.headers.get("content-type", "").partition(";")[0] or "something else"
        raise ValueError(f"The answer is {kind}, and LakeDojo reads JSON and CSV.") from None


def _find_rows(answer) -> list[str]:
    """Where the list of rows is. Without a clear one, the whole answer is one row."""
    if not isinstance(answer, dict):
        return []
    for name in LISTS:
        if _is_list(answer.get(name)) and "id" not in answer:
            return [name]
    if len(answer) == 1 and _is_list(next(iter(answer.values()))):
        return list(answer)
    for name in WRAPPERS:
        if isinstance(answer.get(name), dict) and "id" not in answer:
            return [name, *_find_rows(answer[name])]
    return []


def _is_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(one, dict) for one in value)


def _rows(answer, way: list[str]) -> list:
    if answer is None:
        return []
    found = _look(answer, way, missing := object())
    if found is missing:
        names = ", ".join(list(answer)[:20]) if isinstance(answer, dict) else "a list"
        raise ValueError(f'The answer has no "{".".join(way)}". At the top it has: {names}.')
    if found is None:
        return []
    return found if isinstance(found, list) else [found]


def _flat(row) -> str:
    """The row as a line. What is nested becomes text, and queries can take that apart again."""
    row = row if isinstance(row, dict) else {"value": row}
    return _dump({k: _dump(v) if isinstance(v, (dict, list)) else v for k, v in row.items()})


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _look(value, way: list[str], missing=None):
    """What is at this place. A name can have a dot in it, as in @odata.nextLink."""
    if not way:
        return value
    if isinstance(value, dict):
        for end in range(len(way), 0, -1):
            if (name := ".".join(way[:end])) in value:
                return _look(value[name], way[end:], missing)
    return missing


def _address(found) -> str | None:
    if isinstance(found, dict):
        found = found.get("href") or found.get("link") or found.get("url")
    # Something like "next": 3 is the number of a page, and not an address.
    return found if isinstance(found, str) and re.match(r"https?://|/|\?|\S+\?\S+=", found) else None


def _problem(reply: httpx2.Response) -> str:
    said = ""
    try:
        said = json.loads(reply.content)
        while isinstance(said, (dict, list)) and said:
            if isinstance(said, list):
                said = said[0]
                continue
            names = (
                "error_description",
                "message",
                "detail",
                "title",
                "error",
                "errors",
                "value",
                "description",
            )
            said = next((said[name] for name in names if said.get(name)), "")
    except ValueError:
        pass
    said = re.sub(r"\s+", " ", str(said or "")).strip()[:300]
    return f"The service answered with error {reply.status_code}{f': {said}' if said else '.'}"


def _message(error: Exception, secrets: list[str]) -> str:
    if isinstance(error, httpx2.ConnectError) and "certificate" in str(error).lower():
        said = "The certificate of the service is not valid for this address."
    elif isinstance(error, httpx2.HTTPError):
        said = f"Can't reach the service ({error or type(error).__name__})."
    else:
        said = str(error).split("\n\n")[0]
    for secret in secrets:
        if len(secret) >= 6:
            said = said.replace(secret, "…").replace(quote(secret, safe=""), "…")
    return said.strip() or type(error).__name__
