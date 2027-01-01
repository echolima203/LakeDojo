"""Setup, sign-in and user management."""

import os
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, StringConstraints

from .leaving import end_work_soon
from .security import (
    EASY,
    easy_to_guess,
    hash_password,
    hash_token,
    may_sign_in,
    new_token,
    right_password,
    verify_password,
)

router = APIRouter(prefix="/api")

COOKIE = "lakedojo_session"
SESSION_DAYS = 14
SETUP_LOCK = 7_301_002
USER_FIELDS = "id, email, name, role, active, created_at, last_login_at"
ROLES = {"viewer": 0, "editor": 1, "admin": 2}
# The page says in which workspace it is, because two tabs can be in two of them.
WORKSPACE_HEADER = "x-lakedojo-workspace"
NO_WORKSPACE = "You are not in a workspace yet. Ask an admin to add you to one."
NOT_IN_IT = "You are not in this workspace."

Role = Literal["admin", "editor", "viewer"]
Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$"),
]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Password = Annotated[str, StringConstraints(min_length=10, max_length=200)]


class Account(BaseModel):
    email: Email
    name: Name
    password: Password


class NewUser(Account):
    role: Role
    password: Password | None = None
    """Nothing is for someone who signs in through the company, when single sign-on is on."""


class Credentials(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254)]
    password: Annotated[str, StringConstraints(max_length=200)]


class UserChange(BaseModel):
    name: Name | None = None
    role: Role | None = None
    active: bool | None = None
    password: Password | None = None


class PasswordChange(BaseModel):
    current: Annotated[str, StringConstraints(max_length=200)]
    new: Password


def database(request: Request):
    with request.app.state.pool.connection() as con:
        yield con


# "function" scope commits before the reply is sent, so the next request sees the change.
Db = Annotated[psycopg.Connection, Depends(database, scope="function")]


def in_workspace(db: psycopg.Connection, account: dict, wanted: int | None, strict: bool = True) -> dict:
    """The account, with where the person works now and what they may do there.

    "role" is what the rest of LakeDojo goes by: admin for an admin of LakeDojo, otherwise editor or
    viewer as the workspace says. Without `wanted` it is the workspace where they last worked."""
    found = db.execute(
        """SELECT w.id, w.name, role_in(w.id, %(user)s) AS role, manages(w.id, %(user)s) AS manages
           FROM workspaces w, users u
           WHERE u.id = %(user)s AND role_in(w.id, u.id) IS NOT NULL
           ORDER BY w.id IS NOT DISTINCT FROM %(wanted)s DESC, w.id IS NOT DISTINCT FROM u.workspace_id DESC,
               w.id
           LIMIT 1""",
        {"user": account["id"], "wanted": wanted},
    ).fetchone()
    if strict and not found:
        raise HTTPException(403, NO_WORKSPACE)
    if strict and wanted is not None and found["id"] != wanted:
        raise HTTPException(403, NOT_IN_IT)
    return account | {
        "admin": account["role"] == "admin",
        "role": found["role"] if found else "viewer",
        "manages": bool(found and found["manages"]),
        "workspace": found and found["id"],
        "workspace_name": found and found["name"],
    }


def person_in(db: psycopg.Connection, user_id: int, workspace: int) -> dict | None:
    """Someone who is not at the page, as they are in a workspace: the owner of a job, or the person
    who deployed an app. Nothing when they are not in it any more."""
    account = db.execute(f"SELECT {USER_FIELDS} FROM users WHERE id = %s AND active", [user_id]).fetchone()
    if not account:
        return None
    try:
        return in_workspace(db, account, workspace)
    except HTTPException:
        return None


def who(user: dict, **more) -> dict:
    """For the queries that ask what a person may see."""
    return {"user": user["id"], "role": user["role"], "workspace": user["workspace"], **more}


def mine(user: dict) -> list:
    """For what is only the person's own, in the workspace where they are."""
    return [user["id"], user["workspace"]]


def asked_workspace(request: Request) -> int | None:
    """A link can't send the header, so it can say it in its address."""
    said = request.headers.get(WORKSPACE_HEADER) or request.query_params.get("workspace")
    if said is None:
        return None
    if not said.isascii() or not said.isdigit() or len(said) > 18:
        raise HTTPException(403, NOT_IN_IT)
    return int(said)


def account_of(db: psycopg.Connection, session: str | None) -> dict:
    account = (
        session
        and db.execute(
            f"""SELECT {USER_FIELDS} FROM users JOIN sessions ON user_id = id
            WHERE token_hash = %s AND expires_at > now() AND active""",
            [hash_token(session)],
        ).fetchone()
    )
    if not account:
        raise HTTPException(401, "Please sign in.")
    return account


def current_user(db: Db, request: Request, lakedojo_session: Annotated[str | None, Cookie()] = None) -> dict:
    return in_workspace(db, account_of(db, lakedojo_session), asked_workspace(request))


User = Annotated[dict, Depends(current_user)]


def signed_in(request: Request, lakedojo_session: Annotated[str | None, Cookie()] = None) -> dict:
    """Like User, but gives the database connection back before the long work starts."""
    with request.app.state.pool.connection() as db:
        return current_user(db, request, lakedojo_session)


SignedIn = Annotated[dict, Depends(signed_in)]


def require(role: Role):
    """Allow this role and any role above it."""

    def check(user: User) -> dict:
        if ROLES[user["role"]] < ROLES[role]:
            raise HTTPException(403, f"This needs the {role} role.")
        return user

    return check


Admin = Annotated[dict, Depends(require("admin"))]
"""An admin of LakeDojo as a whole. Someone who is only the admin of a workspace is an editor here."""


def with_workspaces(db: psycopg.Connection, user: dict) -> dict:
    """What the page needs to know about the person who signed in."""
    theirs = db.execute(
        "SELECT w.id, w.name FROM workspaces w WHERE role_in(w.id, %s) IS NOT NULL ORDER BY lower(w.name)",
        [user["id"]],
    ).fetchall()
    return user | {"workspaces": theirs}


def enter(db: psycopg.Connection, request: Request, user_id: int) -> dict:
    account = db.execute(f"SELECT {USER_FIELDS} FROM users WHERE id = %s", [user_id]).fetchone()
    return with_workspaces(db, in_workspace(db, account, None, strict=False))


def start_session(db: psycopg.Connection, response: Response, user_id: int) -> None:
    token = new_token()
    db.execute("DELETE FROM sessions WHERE expires_at < now()")
    db.execute(
        "INSERT INTO sessions VALUES (%s, %s, now() + make_interval(days => %s))",
        [hash_token(token), user_id, SESSION_DAYS],
    )
    db.execute("UPDATE users SET last_login_at = now() WHERE id = %s", [user_id])
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="strict",
        secure=os.environ.get("LAKEDOJO_HTTPS") == "true",
    )


def refuse_easy(password: str, email: str, name: str) -> None:
    if easy_to_guess(password, email.partition("@")[0], email, name):
        raise HTTPException(422, EASY)


def sso_is_on(db: psycopg.Connection, only: bool = False) -> bool:
    """Whether people sign in through the company. `only`: whether that is the one way for those who
    are no admins of LakeDojo."""
    found = db.execute("SELECT enabled, passwords FROM sso").fetchone()
    return found["enabled"] and (not only or found["passwords"] == "admins")


def insert_user(db: psycopg.Connection, account: Account, admin: bool) -> dict:
    if account.password is None:
        if not sso_is_on(db):
            raise HTTPException(422, "Enter a password.")
    else:
        refuse_easy(account.password, account.email, account.name)
    try:
        return db.execute(
            f"""INSERT INTO users (email, name, password_hash, role)
                VALUES (%s, %s, %s, %s) RETURNING {USER_FIELDS}""",
            [
                account.email,
                account.name,
                account.password and hash_password(account.password),
                "admin" if admin else "member",
            ],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "Someone already uses this email address.") from None


def set_member(db: psycopg.Connection, workspace: int, user_id: int, role: str) -> None:
    db.execute(
        """INSERT INTO workspace_members VALUES (%s, %s, %s)
           ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = excluded.role""",
        [workspace, user_id, role],
    )


def has_users(db: psycopg.Connection) -> bool:
    return db.execute("SELECT EXISTS (SELECT FROM users) AS found").fetchone()["found"]


@router.get("/status")
def status(db: Db):
    return {"setup_needed": not has_users(db)}


@router.post("/setup", status_code=201)
def setup(account: Account, db: Db, request: Request, response: Response):
    """Create the first account, as admin. Works once."""
    db.execute("SELECT pg_advisory_xact_lock(%s)", [SETUP_LOCK])
    if has_users(db):
        raise HTTPException(409, "LakeDojo is already set up. Please sign in.")
    user = insert_user(db, account, admin=True)
    start_session(db, response, user["id"])
    return enter(db, request, user["id"])


@router.post("/login")
def login(credentials: Credentials, db: Db, request: Request, response: Response):
    throttle = request.app.state.throttle
    place = request.client.host if request.client else ""
    keys = may_sign_in(throttle, credentials.email.lower(), place)
    if not keys:
        raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
    found = db.execute(
        "SELECT id, password_hash, role FROM users WHERE lower(email) = lower(%s) AND active",
        [credentials.email],
    ).fetchone()
    if not verify_password(credentials.password, found and found["password_hash"]):
        raise HTTPException(401, "Wrong email or password.")
    right_password(throttle, keys)
    # Admins of LakeDojo keep their passwords, so that trouble at the identity provider locks nobody out.
    if found["role"] != "admin" and sso_is_on(db, only=True):
        raise HTTPException(403, "Passwords are turned off here. Use the single sign-on button.")
    start_session(db, response, found["id"])
    return enter(db, request, found["id"])


@router.post("/logout", status_code=204)
def logout(db: Db, response: Response, lakedojo_session: Annotated[str | None, Cookie()] = None):
    if lakedojo_session:
        db.execute("DELETE FROM sessions WHERE token_hash = %s", [hash_token(lakedojo_session)])
    response.delete_cookie(COOKIE)


@router.get("/me")
def me(db: Db, request: Request, lakedojo_session: Annotated[str | None, Cookie()] = None):
    """Also for someone who is in no workspace, or not any more in the one that the page was in."""
    account = account_of(db, lakedojo_session)
    try:
        wanted = asked_workspace(request)
    except HTTPException:
        wanted = None
    return with_workspaces(db, in_workspace(db, account, wanted, strict=False))


@router.post("/me/workspace/{workspace}", status_code=204)
def remember_workspace(workspace: int, db: Db, lakedojo_session: Annotated[str | None, Cookie()] = None):
    """Where the person goes on working, so that a new tab opens there."""
    account = account_of(db, lakedojo_session)
    in_workspace(db, account, workspace)
    db.execute("UPDATE users SET workspace_id = %s WHERE id = %s", [workspace, account["id"]])


@router.post("/me/password", status_code=204)
def change_my_password(
    change: PasswordChange,
    db: Db,
    request: Request,
    response: Response,
    lakedojo_session: Annotated[str | None, Cookie()] = None,
):
    user = account_of(db, lakedojo_session)
    throttle, key = request.app.state.throttle, f"change:{user['id']}"
    if not throttle.try_start(key):
        raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
    stored = db.execute("SELECT password_hash FROM users WHERE id = %s", [user["id"]]).fetchone()
    if stored["password_hash"] is None:
        throttle.take_back(key)
        raise HTTPException(400, "You sign in through your company, so you have no password here.")
    if not verify_password(change.current, stored["password_hash"]):
        raise HTTPException(400, "The current password is wrong.")
    throttle.succeeded(key)
    refuse_easy(change.new, user["email"], user["name"])
    db.execute(
        "UPDATE users SET password_hash = %s WHERE id = %s",
        [hash_password(change.new), user["id"]],
    )
    # Sign out everywhere else, then keep this browser signed in.
    db.execute("DELETE FROM sessions WHERE user_id = %s", [user["id"]])
    start_session(db, response, user["id"])


PEOPLE = f"""
    SELECT {", ".join(f"u.{field}" for field in USER_FIELDS.split(", ") if field != "role")},
        u.role = 'admin' AS admin,
        CASE WHEN u.role = 'admin' THEN 'admin' ELSE
            (SELECT role FROM workspace_members WHERE user_id = u.id AND workspace_id = %(workspace)s)
        END AS role,
        (SELECT coalesce(json_agg(json_build_object('id', w.id, 'name', w.name, 'role', m.role)
                ORDER BY lower(w.name)), '[]')
            FROM workspace_members m JOIN workspaces w ON w.id = m.workspace_id
            WHERE m.user_id = u.id) AS workspaces
    FROM users u"""


@router.get("/users")
def list_users(user: Admin, db: Db):
    """Every account. "role" is what the person is in the workspace of the admin who asks."""
    return db.execute(f"{PEOPLE} ORDER BY lower(u.name), u.id", who(user)).fetchall()


def show_user(db: psycopg.Connection, user: dict, user_id: int) -> dict:
    return db.execute(f"{PEOPLE} WHERE u.id = %(id)s", who(user, id=user_id)).fetchone()


@router.post("/users", status_code=201)
def add_user(new: NewUser, user: Admin, db: Db):
    """An admin is one of LakeDojo. Anyone else starts in the workspace of the admin who adds them."""
    made = insert_user(db, new, new.role == "admin")
    if new.role != "admin":
        set_member(db, user["workspace"], made["id"], new.role)
    return show_user(db, user, made["id"])


@router.patch("/users/{user_id}")
def change_user(user_id: int, change: UserChange, me: Admin, db: Db, request: Request):
    # Lock the admins, so two of them cannot remove each other at the same moment.
    admins = db.execute(
        "SELECT id FROM users WHERE role = 'admin' AND active ORDER BY id FOR UPDATE"
    ).fetchall()
    loses_admin = change.active is False or change.role not in (None, "admin")
    if loses_admin and [a["id"] for a in admins] == [user_id]:
        raise HTTPException(409, "LakeDojo needs at least one active admin.")
    if change.password:
        old = db.execute("SELECT email, name FROM users WHERE id = %s", [user_id]).fetchone()
        if old:
            refuse_easy(change.password, old["email"], change.name or old["name"])
    user = db.execute(
        """UPDATE users SET name = coalesce(%s, name), role = coalesce(%s, role),
                active = coalesce(%s, active), password_hash = coalesce(%s, password_hash)
            WHERE id = %s RETURNING id""",
        [
            change.name,
            change.role and ("admin" if change.role == "admin" else "member"),
            change.active,
            change.password and hash_password(change.password),
            user_id,
        ],
    ).fetchone()
    if not user:
        raise HTTPException(404, "This user does not exist.")
    if change.password or change.active is False:
        db.execute("DELETE FROM sessions WHERE user_id = %s", [user_id])
    # Also when the account is switched off, or its tokens would work again when it is switched on.
    if change.password or change.active is False:
        db.execute("DELETE FROM api_tokens WHERE user_id = %s", [user_id])
    if change.active is False or change.role:
        end_work_soon(request.app.state, user_id)
    if change.role in ("editor", "viewer"):
        set_member(db, me["workspace"], user_id, change.role)
    return show_user(db, me, user_id)
