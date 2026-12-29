"""What an app can use of LakeDojo.

import lakedojo

lakedojo.sql("SELECT * FROM sales.orders WHERE country = $country", country="France")
lakedojo.database().execute("CREATE TABLE IF NOT EXISTS notes (text)")
lakedojo.person().name
"""

import json
import os
import socket
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

DATA = Path(os.environ["LAKEDOJO_APP_DATA"])
"""A folder that only this app can use. What is in it stays, also when the app is deployed again."""


class SqlError(Exception):
    pass


def sql(query: str, **values):
    """The rows of a SELECT as a pandas DataFrame, with the rights of whoever deployed the app.

    Write $name in the SQL for each value, and never put what people typed in the SQL itself.
    Gives at most 1,000,000 rows.
    """
    import pyarrow

    texts = {name: None if value is None else str(value) for name, value in values.items()}
    request = {"key": os.environ["LAKEDOJO_APP_KEY"], "sql": query, "values": texts}
    with socket.socket(socket.AF_UNIX) as connection:
        try:
            connection.connect(os.environ["LAKEDOJO_TABLES"])
            connection.sendall(json.dumps(request).encode() + b"\n")
            with connection.makefile("rb") as answer:
                about = json.loads(answer.readline() or b'{"error": "LakeDojo did not answer. Try again."}')
                if "error" in about:
                    raise SqlError(about["error"])
                return pyarrow.ipc.open_stream(answer).read_all().to_pandas()
        except OSError as problem:
            raise SqlError("LakeDojo can't be reached now. Try again.") from problem


def database(name: str = "data") -> sqlite3.Connection:
    """The app's own SQLite database. Rows can be read by the names of the columns."""
    if not name.replace("_", "").isalnum():
        raise ValueError("Use only letters, digits and _ in the name of a database.")
    connection = sqlite3.connect(DATA / f"{name}.db", timeout=30, check_same_thread=False, autocommit=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


@dataclass(frozen=True)
class Person:
    name: str
    email: str


def person(request=None) -> Person:
    """Who is using the app. In a FastAPI app, give it the request."""
    if request is None:
        import streamlit

        headers = streamlit.context.headers
    else:
        headers = request.headers
    name = unquote(headers.get("X-Forwarded-Preferred-Username", ""))
    return Person(name, headers.get("X-Forwarded-Email", ""))
