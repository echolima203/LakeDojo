"""Git folders: a folder in the workspace that follows a branch of a Git repository.

Queries are .sql files there, notebooks .ipynb and dashboards .dashboard.json.
All other files stay in Git only, and are never changed. Nothing goes to Git before the person commits it.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, ValidationError

from . import notebook_file
from .api import ROLES, Db, SignedIn
from .app_content import from_git, in_git
from .catalog import Editor
from .dashboard_content import Dashboard
from .git_host import GitHub, host_of, page_for
from .git_remote import GitRemote, Snapshot, valid_branch
from .lake import LakeError
from .workspace import NAME_TAKEN, check_folder, keep_version

router = APIRouter(prefix="/api/git")

MAX_ITEMS = 2000
KINDS = {".sql": "query", ".ipynb": "notebook", ".dashboard.json": "dashboard", ".app.json": "app"}
ENDINGS = {kind: end for end, kind in KINDS.items()}


def _address(url: str) -> str:
    parts = urlsplit(url)
    schemes = ("https", "http") if os.environ.get("LAKEDOJO_GIT_ALLOW_HTTP") == "true" else ("https",)
    if parts.scheme not in schemes or not parts.hostname or parts.path.strip("/") == "":
        raise ValueError("not an https address")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("only the address, without a token")
    return url.rstrip("/")


def _branch(name: str) -> str:
    if name and not valid_branch(name):
        raise ValueError("not a name for a branch")
    return name


Url = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^[\x21-\x7e]+$"),
    AfterValidator(_address),
]
Token = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000, pattern=r"^[\x21-\x7e]*$")]
Branch = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200), AfterValidator(_branch)]


class NewGitFolder(BaseModel):
    url: Url
    branch: Branch = ""
    token: Token = ""
    parent_id: int | None = None


class NewToken(BaseModel):
    token: Token


class Pull(BaseModel):
    branch: Branch = ""
    """Another branch, which the folder follows from then on."""
    keep: dict[str, Literal["mine", "theirs"]] = {}
    """For each file that changed on both sides: which one to keep."""


class CommitRequest(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
    paths: Annotated[list[str], Field(min_length=1)]
    new_branch: Branch = ""


class NewPullRequest(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20_000)] = ""
    into: Branch = ""


@dataclass
class File:
    """A query or notebook in the folder, as it would be in Git."""

    item_id: int
    text: str

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def to_text(kind: str, content: str) -> str:
    if kind == "notebook":
        return notebook_file.to_file(content)
    if kind == "dashboard":
        dashboard = Dashboard.model_validate_json(content).model_dump()
        # Only maps have these, so the files of other dashboards stay as they were.
        for widget in dashboard["widgets"]:
            for name in ("lat", "lon"):
                if not widget[name]:
                    del widget[name]
        return json.dumps(dashboard, indent=1, ensure_ascii=False) + "\n"
    if kind == "app":
        return in_git(content)
    return content if content.endswith("\n") or not content else content + "\n"


def to_content(path: str, data: bytes | None) -> str | None:
    """What LakeDojo keeps of this file, or None when it can't be used here."""
    kind = kind_of(path)
    try:
        text = data.decode("utf-8-sig") if data is not None and kind else None
    except UnicodeDecodeError:
        return None
    if text is None or "\x00" in text:
        return None
    if kind == "dashboard":
        try:
            return Dashboard.model_validate_json(text).model_dump_json()
        except ValidationError:
            return None
    if kind == "app":
        try:
            return from_git(text)
        except ValueError:
            return None
    return notebook_file.from_file(text) if kind == "notebook" else text


def kind_of(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if any(len(part) > 200 for part in path.split("/")):
        return None
    return next((kind for end, kind in KINDS.items() if name.endswith(end) and len(name) > len(end)), None)


def file_name(name: str) -> str:
    """Names in LakeDojo are free text, and in Git "/" is for folders."""
    name = "".join("-" if letter in "/\\" or ord(letter) < 32 else letter for letter in name)
    return f"_{name}" if name in (".", "..") or name.lower() == ".git" else name


# The folder with everything below it. "path" is the way there from the top, with a "/" behind each.
BELOW = """
    WITH RECURSIVE below AS (
        SELECT id, ARRAY[]::text[] AS path FROM folders WHERE id = %(folder)s
        UNION ALL
        SELECT f.id, path || f.name FROM folders f JOIN below ON f.parent_id = below.id
    )"""


def files_in(db: psycopg.Connection, folder_id: int) -> dict[str, File]:
    rows = db.execute(
        f"""{BELOW} SELECT i.id, i.kind, i.name, i.content, path
            FROM items i JOIN below b ON b.id = i.folder_id WHERE i.deleted_at IS NULL""",
        {"folder": folder_id},
    ).fetchall()
    found = {}
    for row in rows:
        path = "/".join([*map(file_name, row["path"]), file_name(row["name"]) + ENDINGS[row["kind"]]])
        if path in found:
            raise HTTPException(
                409, f"Two files here would be called {path} in Git. Rename one of them first."
            )
        found[path] = File(row["id"], to_text(row["kind"], row["content"]))
    return found


def saved_files(db: psycopg.Connection, folder_id: int) -> dict[str, dict]:
    rows = db.execute("SELECT * FROM git_files WHERE folder_id = %s", [folder_id])
    return {row["path"]: row for row in rows}


def changes(mine: dict[str, File], saved: dict[str, dict]) -> dict[str, str]:
    """What was done in LakeDojo since the last commit that the folder was the same as."""
    found = {path: "added" for path in mine if path not in saved}
    for path, row in saved.items():
        if path not in mine:
            found[path] = "deleted"
        elif mine[path].hash != row["item_hash"]:
            found[path] = "changed"
    return dict(sorted(found.items()))


def find_git_folder(db: psycopg.Connection, user: dict, folder_id: int, lock: str = "") -> dict:
    found = db.execute(
        f"""SELECT g.*, f.name FROM git_folders g JOIN folders f ON f.id = folder_id
            WHERE folder_id = %s AND owner_id = %s AND f.workspace_id = %s {lock}""",
        [folder_id, user["id"], user["workspace"]],
    ).fetchone()
    if not found:
        raise HTTPException(404, "This Git folder does not exist.")
    return found


def shown(folder: dict) -> dict:
    return {
        "folder_id": folder["folder_id"],
        "url": folder["url"],
        "branch": folder["branch"],
        "has_token": folder["token"] is not None,
    }


def remote_of(state, folder: dict) -> GitRemote:
    try:
        return GitRemote(folder["url"], state.vault.unlock(folder["token"]) if folder["token"] else None)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


def fetch(remote: GitRemote, branch: str | None) -> Snapshot:
    try:
        snapshot = remote.fetch(branch)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error
    if sum(kind_of(path) is not None for path in snapshot.files) > MAX_ITEMS:
        raise HTTPException(422, f"This repository has more than {MAX_ITEMS:,} queries and notebooks.")
    return snapshot


class Writer:
    """Puts files from Git in the workspace."""

    def __init__(self, db: psycopg.Connection, user: dict, folder_id: int) -> None:
        self.db, self.user, self.folder_id = db, user, folder_id
        rows = db.execute(f"{BELOW} SELECT id, path FROM below", {"folder": folder_id}).fetchall()
        self.folders = {tuple(map(file_name, row["path"])): row["id"] for row in rows}

    def folder(self, parts: tuple[str, ...]) -> int:
        if parts not in self.folders:
            made = self.db.execute(
                """INSERT INTO folders (owner_id, workspace_id, parent_id, name) VALUES (%s, %s, %s, %s)
                   RETURNING id""",
                [self.user["id"], self.user["workspace"], self.folder(parts[:-1]), parts[-1]],
            ).fetchone()
            self.folders[parts] = made["id"]
        return self.folders[parts]

    def put(self, path: str, content: str, item_id: int | None) -> int:
        *parts, name = path.split("/")
        kind = kind_of(path)
        if item_id is None:
            return self.db.execute(
                """INSERT INTO items (kind, owner_id, workspace_id, folder_id, name, content, updated_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                [
                    kind,
                    self.user["id"],
                    self.user["workspace"],
                    self.folder(tuple(parts)),
                    name.removesuffix(ENDINGS[kind]),
                    content,
                    self.user["id"],
                ],
            ).fetchone()["id"]
        keep_version(self.db, item_id, content, self.user)
        self.db.execute(
            """UPDATE items SET content = %s, version = version + 1, updated_by = %s, updated_at = now()
               WHERE id = %s""",
            [content, self.user["id"], item_id],
        )
        if kind == "notebook":
            # The results of cells whose code is now different would be misleading.
            self.db.execute("DELETE FROM cell_results WHERE item_id = %s", [item_id])
        return item_id

    def delete(self, path: str, item_id: int) -> None:
        self.db.execute("DELETE FROM items WHERE id = %s", [item_id])
        parts = tuple(path.split("/")[:-1])
        while parts:
            folder_id = self.folders.get(parts)
            self.db.execute(
                "UPDATE items SET folder_id = NULL WHERE folder_id = %s AND deleted_at IS NOT NULL",
                [folder_id],
            )
            used = self.db.execute(
                """SELECT EXISTS (SELECT FROM items WHERE folder_id = %(id)s)
                       OR EXISTS (SELECT FROM folders WHERE parent_id = %(id)s) AS used""",
                {"id": folder_id},
            ).fetchone()["used"]
            if folder_id is None or used:
                return
            self.db.execute("DELETE FROM folders WHERE id = %s", [folder_id])
            del self.folders[parts]
            parts = parts[:-1]

    def save(self, path: str, item_id: int | None, blob: str, item_hash: str) -> None:
        self.db.execute(
            """INSERT INTO git_files (folder_id, path, item_id, blob, item_hash)
               VALUES (%s, %s, (SELECT id FROM items WHERE id = %s), %s, %s)
               ON CONFLICT (folder_id, path) DO UPDATE SET item_id = excluded.item_id, blob = excluded.blob,
                   item_hash = excluded.item_hash""",
            [self.folder_id, path, item_id, blob, item_hash],
        )

    def forget(self, path: str) -> None:
        self.db.execute("DELETE FROM git_files WHERE folder_id = %s AND path = %s", [self.folder_id, path])


def editor(user: SignedIn) -> dict:
    """Like Editor, but without a database connection while we wait for a Git server."""
    if ROLES[user["role"]] < ROLES["editor"]:
        raise HTTPException(403, "This needs the editor role.")
    return user


Waiting = Annotated[dict, Depends(editor)]


@router.get("")
def list_git_folders(user: Editor, db: Db):
    rows = db.execute(
        """SELECT g.* FROM git_folders g JOIN folders f ON f.id = folder_id
           WHERE owner_id = %s AND f.workspace_id = %s""",
        [user["id"], user["workspace"]],
    )
    return [shown(row) for row in rows]


@router.post("", status_code=201)
def add_git_folder(new: NewGitFolder, user: Waiting, request: Request):
    state = request.app.state
    snapshot = fetch(GitRemote(new.url, new.token or None), new.branch or None)
    name = unquote(new.url.rsplit("/", 1)[-1]).removesuffix(".git")[:200] or "Git"
    with state.pool.connection() as db:
        check_folder(db, user, new.parent_id)
        if new.parent_id is not None and _inside_git(db, new.parent_id):
            raise HTTPException(422, "A Git folder can't be inside another one.")
        try:
            folder = db.execute(
                """INSERT INTO folders (owner_id, workspace_id, parent_id, name) VALUES (%s, %s, %s, %s)
                   RETURNING id""",
                [user["id"], user["workspace"], new.parent_id, name],
            ).fetchone()
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, f"{NAME_TAKEN} Rename the folder {name} first.") from None
        db.execute(
            "INSERT INTO git_folders (folder_id, url, branch, token) VALUES (%s, %s, %s, %s)",
            [folder["id"], new.url, snapshot.branch, state.vault.lock(new.token) if new.token else None],
        )
        merged = _merge(db, user, folder["id"], snapshot, {})
        return shown(find_git_folder(db, user, folder["id"])) | merged


def _inside_git(db: psycopg.Connection, folder_id: int) -> bool:
    return db.execute(
        """WITH RECURSIVE above AS (
               SELECT id, parent_id FROM folders WHERE id = %s
               UNION ALL SELECT f.id, f.parent_id FROM folders f JOIN above ON f.id = above.parent_id
           ) SELECT EXISTS (SELECT FROM git_folders JOIN above ON id = folder_id) AS found""",
        [folder_id],
    ).fetchone()["found"]


@router.get("/{folder_id}")
def show_git_folder(folder_id: int, user: Editor, db: Db):
    folder = find_git_folder(db, user, folder_id)
    found = changes(files_in(db, folder_id), saved_files(db, folder_id))
    return shown(folder) | {"changes": [{"path": path, "change": change} for path, change in found.items()]}


@router.put("/{folder_id}/token", status_code=204)
def change_token(folder_id: int, new: NewToken, user: Editor, db: Db, request: Request):
    find_git_folder(db, user, folder_id)
    locked = request.app.state.vault.lock(new.token) if new.token else None
    db.execute("UPDATE git_folders SET token = %s WHERE folder_id = %s", [locked, folder_id])


@router.delete("/{folder_id}", status_code=204)
def disconnect(folder_id: int, user: Editor, db: Db):
    """The folder and what is in it stay, as a normal folder."""
    find_git_folder(db, user, folder_id)
    db.execute("DELETE FROM git_folders WHERE folder_id = %s", [folder_id])


@router.post("/{folder_id}/pull")
def pull(folder_id: int, wish: Pull, user: Waiting, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        folder = find_git_folder(db, user, folder_id)
    snapshot = fetch(remote_of(state, folder), wish.branch or folder["branch"])
    with state.pool.connection() as db:
        merged = _merge(db, user, folder_id, snapshot, wish.keep)
        if not merged["conflicts"]:
            db.execute(
                "UPDATE git_folders SET branch = %s WHERE folder_id = %s", [snapshot.branch, folder_id]
            )
        return merged


@router.get("/{folder_id}/branches")
def list_branches(folder_id: int, user: Waiting, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        folder = find_git_folder(db, user, folder_id)
    try:
        return remote_of(state, folder).branches()
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


def github_of(state, folder: dict) -> GitHub | None:
    if host_of(folder["url"]) != "github" or not folder["token"]:
        return None
    return GitHub(folder["url"], state.vault.unlock(folder["token"]))


@router.get("/{folder_id}/pull-request")
def show_pull_request(folder_id: int, user: Waiting, request: Request):
    """What there is for this branch. "page" is where a person can open one, when LakeDojo can't."""
    state = request.app.state
    with state.pool.connection() as db:
        folder = find_git_folder(db, user, folder_id)
    if folder["head"] is None:
        return {"main": None, "newest": None, "can_open": False, "page": None}
    try:
        github = github_of(state, folder)
        main = github.main_branch() if github else None
        own = bool(github) and main != folder["branch"]
        return {
            "main": main,
            "newest": github.newest(folder["branch"]) if own else None,
            "can_open": own,
            "page": None
            if github or folder["branch"] in ("main", "master")
            else page_for(folder["url"], folder["branch"]),
        }
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/{folder_id}/pull-request", status_code=201)
def open_pull_request(folder_id: int, new: NewPullRequest, user: Waiting, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        folder = find_git_folder(db, user, folder_id)
    try:
        if not (github := github_of(state, folder)):
            raise HTTPException(422, "LakeDojo can open pull requests only on GitHub, with a token.")
        return github.open(folder["branch"], new.into or github.main_branch(), new.title, new.text)
    except LakeError as error:
        raise HTTPException(422, str(error)) from error


# For jobs


def for_job(db: psycopg.Connection, user: dict, item_id: int) -> dict | None:
    """The person's own Git folder that has this item, and its path there. Only for committed items."""
    return db.execute(
        """SELECT g.*, path FROM git_files t JOIN git_folders g USING (folder_id)
           JOIN folders f ON f.id = g.folder_id
           WHERE item_id = %s AND owner_id = %s AND f.workspace_id = %s""",
        [item_id, user["id"], user["workspace"]],
    ).fetchone()


def _merge(db, user: dict, folder_id: int, snapshot: Snapshot, keep: dict[str, str]) -> dict:
    """Takes over what changed in Git. When files changed on both sides, it first asks which to keep."""
    find_git_folder(db, user, folder_id, "FOR UPDATE OF g")
    mine, saved = files_in(db, folder_id), saved_files(db, folder_id)
    changed_here = changes(mine, saved)
    usable, skipped = {}, 0
    for path, blob in snapshot.files.items():
        if path in saved and saved[path]["blob"] == blob:
            usable[path] = None  # the same as before
        elif (content := to_content(path, snapshot.read(path) if kind_of(path) else None)) is not None:
            usable[path] = content
        else:
            skipped += 1
    changed_there = {p for p, content in usable.items() if content is not None} | (
        saved.keys() - usable.keys()
    )

    def text_there(path: str) -> str | None:
        return to_text(kind_of(path), usable[path]) if path in usable else None

    both = [path for path in sorted(changed_there) if path in changed_here]
    both = [path for path in both if text_there(path) != (mine[path].text if path in mine else None)]
    if [path for path in both if path not in keep]:
        return {"conflicts": both, "changed": 0, "skipped": skipped}

    writer = Writer(db, user, folder_id)
    for path in sorted(changed_there):
        own, blob = mine.get(path), snapshot.files.get(path)
        if path in both and keep[path] == "mine":
            # It stays a change that can be committed, now compared with the newer file in Git.
            if path in usable:
                writer.save(path, own.item_id if own else None, blob, "")
            else:
                writer.forget(path)
        elif path not in usable:
            if own:
                writer.delete(path, own.item_id)
            writer.forget(path)
        else:
            text = text_there(path)
            item_id = own.item_id if own else None
            if not own or own.text != text:
                item_id = writer.put(path, usable[path], item_id)
            writer.save(path, item_id, blob, File(item_id, text).hash)
    db.execute("UPDATE git_folders SET head = %s WHERE folder_id = %s", [snapshot.head, folder_id])
    return {"conflicts": [], "changed": len(changed_there), "skipped": skipped}


@router.post("/{folder_id}/commit")
def commit(folder_id: int, new: CommitRequest, user: Waiting, request: Request):
    """Commits the chosen files and pushes them."""
    state = request.app.state
    with state.pool.connection() as db:
        folder = find_git_folder(db, user, folder_id)
        mine = files_in(db, folder_id)
        found = changes(mine, saved_files(db, folder_id))
    if unknown := [path for path in new.paths if path not in found]:
        raise HTTPException(409, f"{unknown[0]} has no changes any more. Look again at what changed.")
    remote = remote_of(state, folder)
    snapshot = fetch(remote, folder["branch"])
    if snapshot.head != folder["head"]:
        raise HTTPException(409, "There are newer changes in Git. Pull them first.")
    if taken := [path for path in new.paths if found[path] == "added" and path in snapshot.files]:
        raise HTTPException(409, f"Git has another {taken[0]} that LakeDojo can't open. Rename yours.")
    edits = {path: mine[path].text.encode() if path in mine else None for path in new.paths}
    author = "".join(letter for letter in user["name"] if letter not in "<>\r\n\x00").strip() or "LakeDojo"
    branch = new.new_branch or folder["branch"]
    try:
        head, blobs = remote.push(snapshot, edits, f"{author} <{user['email']}>", new.message, branch)
    except LakeError as error:
        raise HTTPException(409, str(error)) from error
    with state.pool.connection() as db:
        find_git_folder(db, user, folder_id, "FOR UPDATE OF g")
        writer = Writer(db, user, folder_id)
        for path in new.paths:
            if path in mine:
                writer.save(path, mine[path].item_id, blobs[path], mine[path].hash)
            else:
                writer.forget(path)
        db.execute(
            "UPDATE git_folders SET head = %s, branch = %s WHERE folder_id = %s", [head, branch, folder_id]
        )
    return {"commit": head, "branch": branch}
