"""The small API for programs, and the tokens they use.

A token works only here, under /api/v1. The rest of the API belongs to the pages, works only
with a signed-in browser, and can change at any time.
"""

import uuid
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from .api import ROLES, Db, Name, User, mine, person_in
from .jobs import list_jobs, show_run, start_job
from .lake import LakeError
from .security import hash_token, new_token
from .statement import understand
from .workspace import Sql, Values, run_and_record

router = APIRouter(prefix="/api")

PREFIX = "lakedojo_"
MAX_TOKENS = 50
TOKEN_FIELDS = "id, name, can_change, created_at, expires_at, last_used_at"


class NewToken(BaseModel):
    name: Name
    can_change: bool = False
    days: Literal[30, 90, 365] | None = 90
    """Without a number it works until someone removes it."""


@router.get("/tokens")
def list_tokens(user: User, db: Db):
    return db.execute(
        f"SELECT {TOKEN_FIELDS} FROM api_tokens WHERE user_id = %s AND workspace_id = %s "
        "ORDER BY lower(name), id",
        mine(user),
    ).fetchall()


@router.post("/tokens", status_code=201)
def create_token(new: NewToken, user: User, db: Db):
    """The only time that the token itself is shown. It works in the workspace where it was made."""
    count = db.execute("SELECT count(*) AS n FROM api_tokens WHERE user_id = %s", [user["id"]]).fetchone()
    if count["n"] >= MAX_TOKENS:
        raise HTTPException(409, "You have too many tokens. Remove one first.")
    token = PREFIX + new_token()
    try:
        made = db.execute(
            f"""INSERT INTO api_tokens (user_id, workspace_id, name, token_hash, can_change, expires_at)
                VALUES (%s, %s, %s, %s, %s, now() + make_interval(days => %s)) RETURNING {TOKEN_FIELDS}""",
            [*mine(user), new.name, hash_token(token), new.can_change, new.days],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "You already have a token with this name.") from None
    return made | {"token": token}


@router.delete("/tokens/{token_id}", status_code=204)
def delete_token(token_id: int, user: User, db: Db):
    db.execute(
        "DELETE FROM api_tokens WHERE id = %s AND user_id = %s AND workspace_id = %s", [token_id, *mine(user)]
    )


def token_user(request: Request, authorization: Annotated[str, Header()] = "") -> dict:
    """The person behind the token. Doesn't keep a database connection."""
    kind, _, token = authorization.partition(" ")
    with request.app.state.pool.connection() as db:
        found = (
            kind.lower() == "bearer"
            and db.execute(
                """UPDATE api_tokens t SET last_used_at = now()
                   WHERE t.token_hash = %s AND (t.expires_at IS NULL OR t.expires_at > now())
                   RETURNING t.can_change, t.user_id, t.workspace_id""",
                [hash_token(token.strip())],
            ).fetchone()
        )
        # Not for someone who left the workspace of the token, or whose account is switched off.
        user = found and person_in(db, found["user_id"], found["workspace_id"])
        if user:
            user["can_change"] = found["can_change"]
    if not user:
        raise HTTPException(
            401,
            "Send a valid token in the header: Authorization: Bearer <token>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


Program = Annotated[dict, Depends(token_user)]
READ_ONLY = "This token can only read. Make one that can also change things."


class SqlRequest(BaseModel):
    sql: Sql
    values: Values = {}
    questions: Annotated[int, Field(ge=0)] = 0
    """How many questions to AI models it may ask with ai_query, above the number that needs no yes."""


@router.post("/v1/sql")
def run_sql(new: SqlRequest, user: Program, request: Request):
    """Runs one statement. Mistakes in the SQL are in "error", with the status "failed"."""
    if not user["can_change"]:
        try:
            if understand(new.sql).kind != "select":
                raise HTTPException(403, READ_ONLY)
        except LakeError:
            pass  # Said below, in the same way as always.
    result = run_and_record(
        request.app.state, user, uuid.uuid4(), new.sql, values=new.values, agreed=new.questions, source="api"
    )
    return {
        key: result[key] for key in ("status", "error", "columns", "rows", "row_count", "more", "seconds")
    }


@router.get("/v1/jobs")
def jobs(user: Program, db: Db):
    return [{key: job[key] for key in ("id", "name", "paused", "next_run_at")} for job in list_jobs(user, db)]


@router.post("/v1/jobs/{job_id}/runs", status_code=202)
def start(job_id: int, user: Program, db: Db, request: Request):
    if not user["can_change"]:
        raise HTTPException(403, READ_ONLY)
    if ROLES[user["role"]] < ROLES["editor"]:
        raise HTTPException(403, "This needs the editor role.")
    return start_job(job_id, user, db, request)


@router.get("/v1/jobs/{job_id}/runs/{run_id}")
def job_run(job_id: int, run_id: uuid.UUID, user: Program, db: Db):
    run = show_run(job_id, run_id, user, db)
    steps = [
        {key: step[key] for key in ("name", "kind", "status", "error", "seconds", "rows_sent")}
        for step in run["steps"]
    ]
    return {key: run[key] for key in ("id", "status", "error", "created_at", "seconds")} | {"steps": steps}
