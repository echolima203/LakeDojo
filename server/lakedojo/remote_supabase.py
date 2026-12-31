"""Reads from a Supabase project, which is a PostgreSQL database behind a pooler."""

from pathlib import Path
from typing import TYPE_CHECKING

import psycopg

from . import remote_postgresql

if TYPE_CHECKING:
    from .remote import Remote

CLOUD = (".supabase.com", ".supabase.co")
CERTIFICATE = Path(__file__).with_name("supabase_ca.crt")
"""Supabase signs the certificates of its databases itself, so no system knows them. This is the public
certificate to check them with, from the database settings of any project. It ends in April 2031."""

INTERNAL = {
    "_analytics", "_realtime", "_supavisor", "auth", "cron", "extensions", "graphql", "graphql_public", "net",
    "pgbouncer", "pgsodium", "pgsodium_masks", "pgtle", "realtime", "storage", "supabase_functions",
    "supabase_migrations", "vault",
}  # fmt: skip
"""The schemas of Supabase itself and of its extensions."""


def sign_in(remote: "Remote", minutes: float, read_only: bool = True) -> psycopg.Connection:
    cloud = remote.host.lower().endswith(CLOUD)
    checked = {"sslmode": "verify-full", "sslrootcert": str(CERTIFICATE)} if cloud else {}
    try:
        # The pooler leaves these options out without a word, so they are set later. In its transaction
        # mode a prepared statement can be gone the next time.
        settings = {"options": "", "prepare_threshold": None, **checked}
        return remote_postgresql.sign_in(remote, minutes, read_only, **settings)
    except ConnectionError as error:
        raise ConnectionError(_explain(remote, str(error), cloud)) from None


def connect(remote: "Remote", minutes: float) -> "Session":
    con = sign_in(remote, minutes)
    session = Session(remote.name, con)
    try:
        with session._errors():
            # Everything here is one read-only transaction. A setting for longer than that could stay
            # behind in the pooler, for the next program that gets this connection.
            con.execute(f"SET LOCAL statement_timeout = {int(minutes * 60_000)}")
    except BaseException:
        con.close()
        raise
    return session


def _explain(remote: "Remote", message: str, cloud: bool) -> str:
    if "ENOTFOUND" in message or "Tenant or user not found" in message:
        return (
            "Supabase doesn't find this project there. Copy the connection string again, and check in "
            "Supabase that the project isn't paused."
        )
    if "ENOIDENTIFIER" in message:
        return "The user name must end with a dot and the ID of the project, as in the connection string."
    if cloud and remote.host.lower().startswith("db.") and "FATAL" not in message:
        return (
            f"{message}\nThis is the address of the direct connection, which often works only over IPv6. "
            "Copy the connection string of the session pooler instead."
        )
    return message


class Session(remote_postgresql.Session):
    def tables(self) -> list[dict]:
        return [table for table in super().tables() if table["schema"] not in INTERNAL]
