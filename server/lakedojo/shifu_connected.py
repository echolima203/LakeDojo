"""What Shifu may read of the connected databases, and how it finds its way there.

It has the rights of the person who asks. When that person chose the tables of a chat, it has only
those. A query on some of them costs the person money. An admin can limit how many
one answer makes.
"""

from dataclasses import dataclass, field

import psycopg

from .api import who
from .connections import CONNECTIONS, open_remote
from .lake import LakeError
from .outside import OutsideTable
from .remote import DATABASES, PAID
from .runner import find_table
from .statement import Statement, understand

MAX_NAMES = 150
MAX_FOUND = 100

Table = tuple[str, str, str]


@dataclass
class Connected:
    kinds: dict[str, str] = field(default_factory=dict)
    """The kind of each database that can be used."""
    only: set[Table] | None = None
    """The tables that the person chose, in lower case. None when nothing was chosen."""
    off: bool = False
    max_paid: int | None = None
    """How many queries that cost money one answer may make. None when an admin set no limit."""
    paid: int = 0
    """How many queries that cost money this answer has made."""

    def allows(self, table: OutsideTable) -> bool:
        return table.connection in self.kinds and (
            self.only is None or (table.connection, table.schema.lower(), table.name.lower()) in self.only
        )

    def check(self, statement: Statement, counts: bool = True) -> None:
        """Raises a LakeError when this may not run."""
        # A view can read them too. It was made for that, so only the limits on them count.
        kinds = {remote.kind for view in statement.views for remote in view.remotes.values()}
        if not statement.outside and not statement.remote and not kinds:
            return
        if self.off:
            raise LakeError("An admin has turned off connected databases for Shifu. The person can run it.")
        names = {name for name, _ in statement.remote}
        if unknown := sorted(names - self.kinds.keys()):
            raise LakeError(f"{unknown[0]} is not a connected database that you can use.")
        if names and self.only is not None:
            raise LakeError(
                "The person chose the tables for this chat, so you can't use remote_query. "
                "Read them as connection.schema.table."
            )
        if refused := sorted(table.path for table in statement.outside if not self.allows(table)):
            raise LakeError(f"Not among the tables you can use: {', '.join(refused)}")
        names |= {table.connection for table in statement.outside}
        if counts and any(kind in PAID for kind in kinds | {self.kinds[name] for name in names}):
            if self.max_paid is not None and self.paid >= self.max_paid:
                raise LakeError(
                    f"You have made {self.paid} queries that cost money for this question, and an "
                    "admin allows no more. Answer with what you know, or ask whether you should go on."
                )
            self.paid += 1


def for_question(db: psycopg.Connection, user: dict, chosen: list, settings: dict) -> Connected:
    """`chosen` are the tables of the chat. Those of a connected database have three parts."""
    if not settings["connected"]:
        return Connected(off=True)
    rows = db.execute(CONNECTIONS + " ORDER BY c.name", who(user))
    reading = [row for row in rows if row["kind"] in DATABASES and not row["write_schemas"]]
    kinds = {row["name"]: row["kind"] for row in reading}
    if not chosen:
        return Connected(kinds, max_paid=settings["paid_queries"])
    only = {tuple(part.lower() for part in table) for table in chosen if len(table) == 3}
    kinds = {name: kind for name, kind in kinds.items() if name in {table[0] for table in only}}
    return Connected(kinds, only, max_paid=settings["paid_queries"])


def _tables(state, user: dict, name: str, wait: bool) -> list[dict]:
    remote = open_remote(state, user, name)
    if not wait:
        return state.table_lists.soon(remote)
    found = state.table_lists.known(remote)
    return state.table_lists.read(remote) if not found else found


def listed(state, user: dict, connected: Connected) -> list[str]:
    """The lines about them that go with a question."""
    lines = []
    for name, kind in connected.kinds.items():
        about = DATABASES[kind] + (", where each query costs the person money" if kind in PAID else "")
        if connected.only is not None:
            names = [f"{schema}.{table}" for one, schema, table in sorted(connected.only) if one == name]
            lines.append(f"- {name} ({about}): {', '.join(names)}")
            continue
        try:
            tables = _tables(state, user, name, wait=False)
        except LakeError:
            continue
        schemas: dict[str, list[str]] = {}
        for table in tables:
            schemas.setdefault(table["schema"], []).append(table["name"])
        if not tables:
            what = "use find_tables to see what is in it"
        elif len(tables) <= MAX_NAMES:
            what = "; ".join(f"in {schema}: {', '.join(names)}" for schema, names in schemas.items())
        else:
            counts = ", ".join(f"{schema} ({len(names)})" for schema, names in list(schemas.items())[:200])
            what = f"{len(tables)} tables, so use find_tables. Schemas: {counts}"
        lines.append(f"- {name} ({about}): {what}")
    if lines:
        lines.insert(0, "Connected databases, whose tables you write as connection.schema.table:")
    return lines


def find(state, user: dict, connected: Connected, own: list[str], words: str) -> str:
    """The tables with all of these words in their names."""
    wanted = words.lower().replace(".", " ").split()
    names, problems = list(own), []
    for name in connected.kinds:
        try:
            for table in _tables(state, user, name, wait=True):
                key = (name, table["schema"].lower(), table["name"].lower())
                if connected.only is None or key in connected.only:
                    names.append(f"{name}.{table['schema']}.{table['name']}")
        except LakeError as problem:
            problems.append(str(problem))
    found = [name for name in names if all(word in name.lower() for word in wanted)]
    lines = found[:MAX_FOUND] or ["No table has this in its name."]
    if len(found) > MAX_FOUND:
        lines.append(f"And {len(found) - MAX_FOUND} more. Use more words.")
    return "\n".join([*lines, *problems])


def describe(state, user: dict, connected: Connected, name: str) -> str | None:
    """The columns of a table. None when it can't be used."""
    try:
        [table] = understand(f"SELECT * FROM {name}").outside
    except (LakeError, ValueError):
        return None
    if not connected.allows(table):
        return None
    try:
        with open_remote(state, user, table.connection).open() as session:
            _, columns = find_table(session, table)
    except LakeError as problem:
        return str(problem)
    lines = [f"  {c['name']} ({c['type']}{', key' if c['key'] else ''})" for c in columns]
    return "\n".join([name, *lines])
