"""Reads and writes a branch of a Git repository over HTTPS, without keeping a copy of it.

This uses dulwich instead of the git program, because git also runs hooks, filters and helpers
that a repository or its settings can choose.
"""

import os
import socket
import tempfile
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from dulwich.client import HTTPUnauthorized, Urllib3HttpGitClient
from dulwich.errors import GitProtocolError, NotGitRepository
from dulwich.object_store import MemoryObjectStore, commit_tree_changes, iter_tree_contents
from dulwich.objects import Blob, Commit, Tree
from dulwich.pack import pack_objects_to_data
from dulwich.refs import check_ref_format
from urllib3 import HTTPConnectionPool, HTTPSConnectionPool, ProxyManager
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.exceptions import HTTPError

from . import web_access
from .lake import LakeError

MAX_DOWNLOAD = 200 * 2**20
# Larger files are left on the server. Nothing in LakeDojo is that large.
MAX_FILE = 2_000_000
SECONDS = 60
BRANCH = b"refs/heads/"


class GitError(LakeError):
    pass


class Moved(GitError):
    """Someone pushed to the branch in the meantime."""


@dataclass
class Snapshot:
    """The newest files of a branch."""

    branch: str
    head: str | None = None
    """None for a branch without any commit."""
    files: dict[str, str] = field(default_factory=dict)
    """The id of the content of each file, by its path."""
    store: MemoryObjectStore = field(default_factory=MemoryObjectStore)
    modes: dict[str, int] = field(default_factory=dict)

    def read(self, path: str) -> bytes | None:
        """None when the file is too large to have been fetched."""
        blob = self.files[path].encode()
        if blob not in self.store:
            return None
        data = self.store[blob].data
        return data if len(data) <= MAX_FILE else None


INSIDE = "This address is not on the public internet. LakeDojo only reads repositories from there."


def inside_allowed() -> bool:
    """Only for a Git server of one's own on the same network, and for the tests."""
    return os.environ.get("LAKEDOJO_GIT_ALLOW_INSIDE") == "true"


def _public(name: str, port: int) -> socket.socket:
    try:
        return web_access.connect(name, port)
    except web_access.Refused:
        raise GitError(INSIDE) from None


class _PublicHttp(HTTPConnection):
    """Connects only to an address on the public internet, and to the one that was checked."""

    def _new_conn(self) -> socket.socket:
        return _public(self._dns_host, self.port)


class _PublicHttps(HTTPSConnection):
    def _new_conn(self) -> socket.socket:
        return _public(self._dns_host, self.port)


class _PublicHttpPool(HTTPConnectionPool):
    ConnectionCls = _PublicHttp


class _PublicHttpsPool(HTTPSConnectionPool):
    ConnectionCls = _PublicHttps


def _only_public(connections) -> None:
    """A repository can't be one of the other services in here, or something on the network around
    LakeDojo, also not after a redirect. Without this, anyone who may add a Git folder could ask
    those services things through LakeDojo."""
    if inside_allowed():
        return
    if not isinstance(connections, ProxyManager):
        connections.pool_classes_by_scheme = {"http": _PublicHttpPool, "https": _PublicHttpsPool}
        connections.clear()
    open_any = connections.urlopen

    def urlopen(method, url, *rest, **more):
        # Through a proxy the connection is the proxy's, so the name is looked up here first.
        parts = urlsplit(url)
        try:
            found = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            raise GitError("There is no server at this address.") from None
        if not all(web_access.is_public(where[0]) for *_, where in found):
            raise GitError(INSIDE)
        return open_any(method, url, *rest, **more)

    connections.urlopen = urlopen


def _only_https(connections) -> None:
    """Doesn't follow a repository from https to an address without encryption, such as one of the
    other services in here. Each step of a redirect comes through urlopen."""
    open_any = connections.urlopen

    def urlopen(method, url, *rest, **more):
        if urlsplit(url).scheme != "https":
            raise GitError("This address leads to one without https, so LakeDojo does not follow it.")
        return open_any(method, url, *rest, **more)

    connections.urlopen = urlopen


class GitRemote:
    def __init__(self, url: str, token: str | None) -> None:
        self.url = url
        parts = urlsplit(url)
        self.path = parts.path
        self.client = Urllib3HttpGitClient(
            f"{parts.scheme}://{parts.netloc}",
            # GitHub and GitLab take any name with a token, and Bitbucket wants this one.
            username="x-token-auth" if token else None,
            password=token,
            timeout=SECONDS,
            quiet=True,
        )
        if parts.scheme == "https":
            _only_https(self.client.pool_manager)
        _only_public(self.client.pool_manager)

    def fetch(self, branch: str | None) -> Snapshot:
        """Without a branch: the one that the repository opens with."""
        wanted: dict[str, bytes] = {}

        def choose(refs, depth=None):
            name = BRANCH + branch.encode() if branch else None
            if not name:
                head = refs.get(b"HEAD")
                same = [ref for ref in refs if ref.startswith(BRANCH) and refs[ref] == head]
                usual = [ref for ref in (BRANCH + b"main", BRANCH + b"master") if ref in same]
                name = (usual or sorted(same) or [None])[0]
            if name and name in refs:
                wanted["name"], wanted["head"] = name, refs[name]
                return [refs[name]]
            wanted["others"] = any(ref.startswith(BRANCH) for ref in refs)
            return []

        snapshot = Snapshot(branch or "main")
        with tempfile.SpooledTemporaryFile(16 * 2**20) as pack, self._errors():
            size = 0

            def keep(data: bytes) -> int:
                nonlocal size
                size += len(data)
                if size > MAX_DOWNLOAD:
                    raise GitError("This repository is too large. LakeDojo can read up to 200 MB.")
                return pack.write(data)

            found = self.client.fetch_pack(
                self.path,
                choose,
                _Nothing(),
                keep,
                depth=1,
                filter_spec=f"blob:limit={MAX_FILE + 1}".encode(),
            )
            if "head" not in wanted:
                if wanted.get("others"):
                    raise GitError(f"This repository has no branch called {branch or 'main'}.")
                return snapshot
            symbolic = (found.symrefs or {}).get(b"HEAD")
            if not branch and symbolic and found.refs.get(symbolic) == wanted["head"]:
                wanted["name"] = symbolic
            pack.seek(0)
            target, commit, _ = snapshot.store.add_pack()
            while part := pack.read(2**20):
                target.write(part)
            commit()
        snapshot.branch = wanted["name"].removeprefix(BRANCH).decode()
        snapshot.head = wanted["head"].decode()
        tree = snapshot.store[wanted["head"]].tree
        for entry in iter_tree_contents(snapshot.store, tree):
            if entry.mode & 0o170000 == 0o100000:  # a normal file, and not a link or a submodule
                try:
                    path = entry.path.decode()
                except UnicodeDecodeError:
                    continue
                snapshot.files[path], snapshot.modes[path] = entry.sha.decode(), entry.mode
        return snapshot

    def branches(self) -> list[str]:
        with self._errors():
            refs = self.client.get_refs(self.path.encode()).refs
        return sorted(
            ref.removeprefix(BRANCH).decode(errors="replace") for ref in refs if ref.startswith(BRANCH)
        )

    def push(
        self, snapshot: Snapshot, changes: dict[str, bytes | None], author: str, message: str, branch: str
    ) -> tuple[str, dict[str, str]]:
        """Adds one commit on top of the snapshot. None in `changes` deletes a file.

        Returns the id of the commit, and of the new content of each file.
        """
        store, before = snapshot.store, set(snapshot.store)
        tree = store[store[snapshot.head.encode()].tree] if snapshot.head else Tree()
        store.add_object(tree)
        edits, blobs = [], {}
        for path, data in changes.items():
            if data is None:
                edits.append((path.encode(), None, None))
                continue
            blob = Blob.from_string(data)
            store.add_object(blob)
            blobs[path] = blob.id.decode()
            edits.append((path.encode(), snapshot.modes.get(path, 0o100644), blob.id))
        commit = Commit()
        commit.tree = commit_tree_changes(store, tree.id, edits)
        commit.parents = [snapshot.head.encode()] if snapshot.head else []
        commit.author = commit.committer = author.encode()
        commit.author_time = commit.commit_time = int(time.time())
        commit.author_timezone = commit.commit_timezone = 0
        commit.encoding = b"UTF-8"
        commit.message = message.strip().encode() + b"\n"
        store.add_object(commit)
        ref = BRANCH + branch.encode()
        same = branch == snapshot.branch

        def update(refs):
            if not same and ref in refs:
                raise GitError(f"There is already a branch called {branch}.")
            if same and refs.get(ref) != (snapshot.head.encode() if snapshot.head else None):
                raise Moved("Someone pushed newer changes. Pull them first.")
            return {ref: commit.id}

        def pack(have, want, *, ofs_delta=False, progress=None):
            new = [(store[name], None) for name in set(store) - before]
            return pack_objects_to_data(new, ofs_delta=ofs_delta)

        with self._errors():
            answer = self.client.send_pack(self.path, update, pack)
        if problem := (answer.ref_status or {}).get(ref):
            raise GitError(f"The server refused these changes: {problem}")
        return commit.id.decode(), blobs

    @staticmethod
    def _errors() -> "_Errors":
        return _Errors()


class _Errors:
    def __enter__(self) -> None:
        pass

    def __exit__(self, kind, error, trace) -> None:
        if isinstance(error, HTTPUnauthorized):
            raise GitError("The server wants a token, or refused this one. It may have expired.") from None
        if isinstance(error, NotGitRepository):
            raise GitError("There is no repository at this address, or the token can't open it.") from None
        if isinstance(error, GitProtocolError):
            text = str(error)
            if " 403 " in f"{text} ":
                text = "This token isn't allowed to do this."
            raise GitError(f"The Git server answered: {text[:500]}") from None
        if isinstance(error, (HTTPError, OSError)) and not isinstance(error, GitError):
            # Not the details: they would tell what answers at an address.
            raise GitError(
                "This address can't be reached, or what answers there is not a Git server."
            ) from None


class _Nothing:
    """Tells the server that we have no commits yet."""

    shallow: set = set()
    unshallow: set = set()

    def __next__(self):
        return None

    next = __next__

    def ack(self, sha) -> None:
        pass

    def nak(self) -> None:
        pass

    def update_shallow(self, shallow, unshallow) -> None:
        pass


def valid_branch(name: str) -> bool:
    try:
        return check_ref_format(BRANCH + name.encode())
    except ValueError:
        return False
