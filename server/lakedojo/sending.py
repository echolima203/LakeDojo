"""The step of a job that sends a table of LakeDojo to a table in another PostgreSQL database.

It reads the table with the rights that the owner of the job has at that moment, and writes with the
account of a connection that an admin made for writing.
"""

import uuid
from typing import Annotated, Literal

import psycopg
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from . import query_log
from .catalog import Identifier, find_schema
from .connections import Text, find_writable, open_writable
from .lake import LakeError
from .postgres_writer import Target
from .workspace import read_table

DELETED = "The connection of this step was deleted. Edit the job and choose another one."


class Send(BaseModel):
    from_schema: Identifier
    from_table: Identifier
    connection: Text
    to_schema: Text
    to_table: Text
    mode: Literal["replace", "update"]
    """Replace all rows, or update the ones with the same key and add the others."""
    key: Annotated[list[Text], Field(max_length=32)] = []

    @model_validator(mode="after")
    def _has_key(self) -> "Send":
        if self.mode == "replace":
            self.key = []
        elif not self.key or len(set(self.key)) < len(self.key):
            raise ValueError("Choose at least one key column, and each one once.")
        return self

    @property
    def name(self) -> str:
        return f"{self.from_schema}.{self.from_table} to {self.connection}.{self.to_schema}.{self.to_table}"


def check(db: psycopg.Connection, user: dict, send: Send) -> int:
    """Raises when this person can't use it. Returns the id of the connection. It doesn't connect: that
    the tables exist and match is checked in each run."""
    find_schema(db, user, send.from_schema, "read")
    found = find_writable(db, user, send.connection)
    if send.to_schema not in found["write_schemas"]:
        raise HTTPException(
            422, f"{send.connection} may not write in the schema {send.to_schema}. An admin can allow it."
        )
    return found["id"]


def run(state, user: dict, run_id: uuid.UUID, step: dict) -> dict:
    """Sends the rows. `step` is a row of job_steps."""
    if step["connection_id"] is None:
        raise LakeError(DELETED)
    with state.pool.connection() as db:
        name = db.execute("SELECT name FROM connections WHERE id = %s", [step["connection_id"]]).fetchone()
    send = Send(**step["send"], connection=name["name"])
    if user["role"] == "viewer":
        raise LakeError("A viewer can't send tables. Ask an admin to make you an editor.")
    target = Target(send.to_schema, send.to_table, send.mode, send.key)

    def write(rows, running, go_on) -> dict:
        with open_writable(state, user, send.connection, running.minutes) as running.remote:
            try:
                return running.remote.send(rows, target, go_on)
            finally:
                running.remote = None

    with query_log.logged(state, user, run_id, "job"):
        return read_table(state, user, run_id, (send.from_schema, send.from_table), write)


def describe(send: dict, done: dict) -> str:
    """What a run did, for people."""
    rows = f"{done['rows']:,} row{'' if done['rows'] == 1 else 's'} sent."
    if send["mode"] == "replace":
        return f"{rows} They replaced the {done['removed']:,} that were there."
    same = done["rows"] - done["new"] - done["changed"]
    return f"{rows} {done['new']:,} new, {done['changed']:,} updated, {same:,} already the same."
