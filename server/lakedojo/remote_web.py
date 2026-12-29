"""What reading from a data warehouse over the web has in common: Snowflake and BigQuery.

Both run a query on their own, and hand over the result as pages of JSON.
"""

import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx2
import pyarrow as pa

from .remote_base import CONNECT_SECONDS, RemoteError, make_table, reach

ERRORS = (httpx2.HTTPError, pa.ArrowException, OSError, ArithmeticError, ValueError, LookupError, TypeError)


class WebSession:
    service = ""
    """How messages call it."""

    def __init__(self, name: str, address: str, headers: dict[str, str]) -> None:
        self.name = name
        self.web = httpx2.Client(
            base_url=address,
            timeout=httpx2.Timeout(CONNECT_SECONDS, read=60),
            headers={"User-Agent": "LakeDojo", "Accept": "application/json", **headers},
        )
        self._stop = threading.Event()
        self._running: str | None = None

    def __enter__(self) -> "WebSession":
        return self

    def __exit__(self, *_) -> None:
        if self._running:
            # Otherwise it goes on there, and can cost money.
            try:
                self._end(self._running)
            except (RemoteError, *ERRORS):
                pass  # It has just ended, or its time limit stops it.
        self.close()

    def _end(self, running: str) -> None:
        """Stops the query with this id."""
        raise NotImplementedError

    def close(self) -> None:
        self.web.close()

    def cancel(self) -> None:
        self._stop.set()

    def _wait(self, seconds: float) -> None:
        if self._stop.wait(seconds):
            raise RemoteError("Stopped.")

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {self.message(error)}")

    @classmethod
    def message(cls, error: Exception) -> str:
        if isinstance(error, (LookupError, TypeError)):
            return f"{cls.service} gave an answer that LakeDojo doesn't understand."
        return str(error).strip() or type(error).__name__


def open_web(session: WebSession, host: str, port: int, check: Callable[[], None]) -> WebSession:
    """The same session, once the check has worked."""
    try:
        check()
    except (RemoteError, *ERRORS) as error:
        session.close()
        if isinstance(error, httpx2.ConnectError):
            # For a name with two addresses, its error is often about the one that never works.
            try:
                reach(host, port)
            except OSError as better:
                error = better
        raise ConnectionError(session.message(error)) from None
    return session


def tables_of(pages: Iterator[list[list]], schema: pa.Schema, read: list[Callable]) -> Iterator[pa.Table]:
    """Each page of rows, where every value is a text or None, or what `read` can take."""
    for rows in pages:
        columns = zip(*rows, strict=True) if rows else [()] * len(schema)
        yield make_table(
            list(
                zip(
                    *(
                        [None if value is None else change(value) for value in column]
                        for column, change in zip(columns, read, strict=True)
                    ),
                    strict=True,
                )
            ),
            schema,
        )


def as_json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def from_seconds(value: str) -> datetime:
    """A moment without a zone, from the seconds since 1970."""
    return from_micros(int(Decimal(value) * 1_000_000))


def from_micros(value: str | int) -> datetime:
    whole, rest = divmod(int(value), 1_000_000)
    try:
        return datetime.fromtimestamp(whole, UTC).replace(microsecond=rest, tzinfo=None)
    except (ValueError, OverflowError, OSError):
        raise ValueError("A time in the result is outside the years 1 to 9999.") from None


def with_zone(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC)


def from_days(value: str) -> date:
    return date.fromordinal(date(1970, 1, 1).toordinal() + int(value))
