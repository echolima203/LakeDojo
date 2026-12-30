"""A dashboard that people see with its owner's access to tables, when the owner chose that.

It counts for the SQL that the owner wrote or approved. When someone else changes a query, that one runs
with the access of whoever looks, until the owner approves it. Otherwise everyone who may change the
dashboard could read all that the owner can read.
"""

import hashlib

import psycopg

from .api import person_in
from .dashboard_content import Dashboard


def _hash(sql: str) -> str:
    return hashlib.sha256(sql.encode()).hexdigest()


def queries(dashboard: Dashboard) -> dict[str, str]:
    """The SQL of each widget and filter by its hash, with the name that people see."""
    parts = [(one.sql, one.label or one.name) for one in dashboard.filters if one.sql.strip()]
    return {_hash(sql): name for sql, name in [*parts, *((one.sql, one.title) for one in dashboard.widgets)]}


def approved(db: psycopg.Connection, item_id: int) -> list[str] | None:
    """Nothing when this is off, or when the dashboard has another owner now."""
    found = db.execute(
        """SELECT approved FROM dashboard_sharing s JOIN items i ON i.id = item_id AND i.owner_id = s.owner_id
           WHERE item_id = %s""",
        [item_id],
    ).fetchone()
    return found and found["approved"]


def approve(db: psycopg.Connection, item_id: int, hashes) -> None:
    db.execute("UPDATE dashboard_sharing SET approved = %s WHERE item_id = %s", [sorted(hashes), item_id])


def changed(db: psycopg.Connection, item_id: int, user: dict, before: str, after: str) -> None:
    """Call this when someone saves. What the owner writes is approved, and what somebody else wrote before
    is not, also when the owner then changes something beside it."""
    if (known := approved(db, item_id)) is None:
        return
    old, new = (queries(Dashboard.model_validate_json(content)) for content in (before, after))
    owner = db.execute("SELECT owner_id FROM items WHERE id = %s", [item_id]).fetchone()["owner_id"]
    own = {one for one in new if one not in old} if owner == user["id"] else set()
    approve(db, item_id, (set(known) & set(new)) | own)


def reader(db: psycopg.Connection, user: dict, item_id: int, sql: str) -> dict:
    """The person whose access counts for this query."""
    known = approved(db, item_id)
    if known is None or _hash(sql) not in known:
        return user
    owner = db.execute("SELECT owner_id, workspace_id FROM items WHERE id = %s", [item_id]).fetchone()
    return person_in(db, owner["owner_id"], owner["workspace_id"]) or user
