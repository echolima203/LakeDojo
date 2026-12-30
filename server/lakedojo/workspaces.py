"""Workspaces: who is in each, and which parts of the catalog are open there.

A workspace holds what people make: folders, queries, notebooks, dashboards, apps, jobs, alerts and
chats. The catalog is one for all workspaces. A schema or connection that is closed in a workspace
can't be reached from it by anyone, whatever their rights on it are.

An admin of LakeDojo makes and removes workspaces and opens the catalog. The admin of a workspace
only chooses who is in it.
"""

import contextlib
import threading
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StringConstraints

from .api import Admin, Db, User, who
from .leaving import end_work_soon
from .python_cells import PythonUnavailable

router = APIRouter(prefix="/api/workspaces")

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
MemberRole = Literal["admin", "editor", "viewer"]
TAKEN = "There is already a workspace with this name."


class NewWorkspace(BaseModel):
    name: Name
    description: Description = ""
    catalog_open: bool = True
    """Whether the schemas and connections are open here until someone closes them."""


class WorkspaceChange(BaseModel):
    name: Name | None = None
    description: Description | None = None


class Member(BaseModel):
    role: MemberRole


class Removal(BaseModel):
    name: str
    """Typed again by the admin, because everything in the workspace goes with it."""


class CatalogChange(BaseModel):
    catalog_open: bool | None = None
    schemas: dict[str, bool | None] = {}
    connections: dict[str, bool | None] = {}
    """True opens and false closes. None goes by what holds for the workspace again."""


WORKSPACES = """
    SELECT w.id, w.name, w.description, w.catalog_open, manages(w.id, %(user)s) AS manages,
        (SELECT count(*) FROM workspace_members m JOIN users u ON u.id = m.user_id
            WHERE m.workspace_id = w.id AND u.active AND u.role <> 'admin') AS members,
        (SELECT count(*) FROM items WHERE workspace_id = w.id AND deleted_at IS NULL) AS items,
        (SELECT count(*) FROM jobs WHERE workspace_id = w.id) AS jobs
    FROM workspaces w WHERE role_in(w.id, %(user)s) IS NOT NULL"""


def managed(db: psycopg.Connection, user: dict, workspace: int, lock: str = "") -> dict:
    """A workspace whose members this person may choose."""
    found = db.execute(f"{WORKSPACES} AND w.id = %(id)s {lock}", who(user, id=workspace)).fetchone()
    if not found:
        raise HTTPException(404, "This workspace does not exist, or you are not in it.")
    if not found["manages"]:
        raise HTTPException(403, "Only an admin of this workspace can do this.")
    return found


@router.get("")
def list_workspaces(user: User, db: Db):
    """Those that the person is in. An admin of LakeDojo is in all of them."""
    return db.execute(f"{WORKSPACES} ORDER BY lower(w.name)", who(user)).fetchall()


@router.post("", status_code=201)
def create_workspace(new: NewWorkspace, user: Admin, db: Db):
    try:
        made = db.execute(
            "INSERT INTO workspaces (name, description, catalog_open) VALUES (%s, %s, %s) RETURNING id",
            [new.name, new.description, new.catalog_open],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, TAKEN) from None
    return managed(db, user, made["id"])


@router.patch("/{workspace}")
def change_workspace(workspace: int, change: WorkspaceChange, user: User, db: Db):
    managed(db, user, workspace, "FOR UPDATE OF w")
    try:
        db.execute(
            "UPDATE workspaces SET name = coalesce(%s, name), description = coalesce(%s, description) "
            "WHERE id = %s",
            [change.name, change.description, workspace],
        )
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, TAKEN) from None
    return managed(db, user, workspace)


@router.delete("/{workspace}", status_code=204)
def delete_workspace(workspace: int, sure: Removal, user: Admin, request: Request):
    """With everything that people made in it. The tables stay, because they are in the catalog."""
    state = request.app.state
    with state.pool.connection() as db:
        found = managed(db, user, workspace, "FOR UPDATE OF w")
        if sure.name.strip() != found["name"]:
            raise HTTPException(422, "Type the name of the workspace to remove it.")
        # Locked, so that two admins can't remove the last two at the same moment.
        others = db.execute("SELECT id FROM workspaces WHERE id <> %s FOR UPDATE", [workspace]).fetchall()
        if not others:
            raise HTTPException(409, "This is the only workspace. LakeDojo needs one.")
        apps = db.execute(
            "SELECT id FROM items WHERE workspace_id = %s AND kind = 'app'", [workspace]
        ).fetchall()
        runs = db.execute(
            """SELECT r.id FROM job_runs r JOIN jobs j ON j.id = job_id
               WHERE j.workspace_id = %s AND r.status IN ('waiting', 'running')""",
            [workspace],
        ).fetchall()
        notebooks = {
            row["id"]
            for row in db.execute(
                "SELECT id FROM items WHERE workspace_id = %s AND kind = 'notebook'", [workspace]
            )
        }
        db.execute("DELETE FROM workspaces WHERE id = %s", [workspace])
    for app in apps:
        state.apps.forget(app["id"])
    for run in runs:
        threading.Thread(target=state.jobs.stop, args=[run["id"]], daemon=True).start()
    # Python that still runs for its notebooks would otherwise keep its memory until someone restarts it.
    with contextlib.suppress(PythonUnavailable):
        for one in state.python.overview().get("running", []):
            if one["notebook"] in notebooks:
                state.python.stop(one["user"], one["notebook"])


# Members


@router.get("/{workspace}/members")
def list_members(workspace: int, user: User, db: Db):
    """Who is in it, and who could be added. Admins of LakeDojo are in every workspace."""
    managed(db, user, workspace)
    people = db.execute(
        """SELECT u.id, u.name, u.email, u.active, u.role = 'admin' AS admin, m.role
           FROM users u LEFT JOIN workspace_members m ON m.user_id = u.id AND m.workspace_id = %s
           WHERE u.active OR m.user_id IS NOT NULL ORDER BY lower(u.name), u.id""",
        [workspace],
    ).fetchall()
    return {
        "members": [person for person in people if person["role"] or person["admin"]],
        "others": [
            {key: person[key] for key in ("id", "name", "email")}
            for person in people
            if not person["role"] and not person["admin"]
        ],
    }


@router.put("/{workspace}/members/{user_id}", status_code=204)
def set_member(workspace: int, user_id: int, member: Member, user: User, db: Db, request: Request):
    managed(db, user, workspace, "FOR SHARE OF w")
    try:
        db.execute(
            """INSERT INTO workspace_members VALUES (%s, %s, %s)
               ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = excluded.role""",
            [workspace, user_id, member.role],
        )
    except psycopg.errors.ForeignKeyViolation:
        raise HTTPException(404, "This person does not exist.") from None
    # What runs for them started with the role that they had.
    end_work_soon(request.app.state, user_id)


@router.delete("/{workspace}/members/{user_id}", status_code=204)
def remove_member(workspace: int, user_id: int, user: User, db: Db, request: Request):
    """What the person made stays in the workspace, and nobody else can open what they didn't share."""
    managed(db, user, workspace)
    db.execute("DELETE FROM workspace_members WHERE workspace_id = %s AND user_id = %s", [workspace, user_id])
    db.execute(
        "UPDATE users SET workspace_id = NULL WHERE id = %s AND workspace_id = %s", [user_id, workspace]
    )
    end_work_soon(request.app.state, user_id)


# The catalog


@router.get("/{workspace}/catalog")
def show_catalog(workspace: int, user: Admin, db: Db):
    """Every schema and connection, also the closed ones. So only for admins of LakeDojo."""
    found = managed(db, user, workspace)
    schemas = db.execute(
        """SELECT s.name, schema_open_in(%(id)s, s.id) AS open, x.open IS NOT NULL AS chosen
           FROM schemas s LEFT JOIN workspace_schemas x ON x.schema_id = s.id AND x.workspace_id = %(id)s
           ORDER BY s.name""",
        {"id": workspace},
    ).fetchall()
    connections = db.execute(
        """SELECT c.name, c.kind, connection_open_in(%(id)s, c.id) AS open, x.open IS NOT NULL AS chosen
           FROM connections c
           LEFT JOIN workspace_connections x ON x.connection_id = c.id AND x.workspace_id = %(id)s
           ORDER BY c.name""",
        {"id": workspace},
    ).fetchall()
    return {"catalog_open": found["catalog_open"], "schemas": schemas, "connections": connections}


@router.put("/{workspace}/catalog")
def change_catalog(workspace: int, change: CatalogChange, user: Admin, db: Db):
    managed(db, user, workspace, "FOR UPDATE OF w")
    if change.catalog_open is not None:
        db.execute("UPDATE workspaces SET catalog_open = %s WHERE id = %s", [change.catalog_open, workspace])
    for kind, chosen in (("schema", change.schemas), ("connection", change.connections)):
        for name, opened in chosen.items():
            found = db.execute(f"SELECT id FROM {kind}s WHERE name = %s", [name]).fetchone()
            if not found:
                raise HTTPException(404, f"There is no {kind} called {name[:100]}.")
            if opened is None:
                db.execute(
                    f"DELETE FROM workspace_{kind}s WHERE workspace_id = %s AND {kind}_id = %s",
                    [workspace, found["id"]],
                )
            else:
                db.execute(
                    f"""INSERT INTO workspace_{kind}s VALUES (%s, %s, %s)
                        ON CONFLICT (workspace_id, {kind}_id) DO UPDATE SET open = excluded.open""",
                    [workspace, found["id"], opened],
                )
    return show_catalog(workspace, user, db)


def open_here(db: psycopg.Connection, kind: str, user: dict, thing_id: int) -> None:
    """What someone makes is open where they made it, also when the rest of the catalog is closed there."""
    db.execute(
        f"""INSERT INTO workspace_{kind}s
            SELECT id, %s, true FROM workspaces WHERE id = %s AND NOT catalog_open
            ON CONFLICT (workspace_id, {kind}_id) DO UPDATE SET open = true""",
        [thing_id, user["workspace"]],
    )
