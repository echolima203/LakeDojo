"""The earlier texts of queries, notebooks, dashboards and apps."""

import psycopg
from fastapi import APIRouter, HTTPException

from . import dashboard_sharing
from .api import Db, User
from .workspace import ItemChange, change_item, find_item, keep_version

router = APIRouter(prefix="/api/items/{item_id}/versions")


@router.get("")
def list_versions(item_id: int, user: User, db: Db):
    find_item(db, user, item_id, "read")
    return db.execute(
        """SELECT version, u.name AS person, saved_at, length(content) AS size
           FROM item_versions v LEFT JOIN users u ON u.id = user_id
           WHERE item_id = %s ORDER BY version DESC""",
        [item_id],
    ).fetchall()


def _find(db: psycopg.Connection, item_id: int, version: int) -> dict:
    found = db.execute(
        "SELECT version, content FROM item_versions WHERE item_id = %s AND version = %s", [item_id, version]
    ).fetchone()
    if not found:
        raise HTTPException(404, "This version does not exist any more.")
    return found


@router.get("/{version}")
def show_version(item_id: int, version: int, user: User, db: Db):
    find_item(db, user, item_id, "read")
    return _find(db, item_id, version)


@router.post("/{version}/restore")
def restore_version(item_id: int, version: int, user: User, db: Db):
    """As a new version, so that this can be undone too."""
    item = find_item(db, user, item_id, "write", "FOR UPDATE OF i")
    content = _find(db, item_id, version)["content"]
    keep_version(db, item_id, content, user, apart=True)
    known = dashboard_sharing.approved(db, item_id)
    made = change_item(item_id, ItemChange(version=item["version"], content=content), user, db)
    if known is not None:
        # Somebody else can have written that version, so going back to it approves no SQL.
        dashboard_sharing.approve(db, item_id, known)
    return made
