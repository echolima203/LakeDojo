"""Reads files from a folder in a cloud storage or a shared drive. It never writes there.

A "query" here is the path of a file in that folder, or of many with * in it. DuckDB reads the
files of a storage over the network, so the start of a large file is there at once. Those of a
drive are downloaded first.
"""

import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import suppress
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Protocol

import boto3
import duckdb
import httpx2
import pyarrow as pa
from azure.core.exceptions import AzureError
from azure.storage.blob import ContainerClient
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .lake import LakeError, quote, text
from .remote_base import BATCH, CONNECT_SECONDS, RemoteError
from .remote_drives import GoogleDrive, SharePoint
from .table_files import EXCEL_BYTES, read_sheet

if TYPE_CHECKING:
    from .remote import Remote

ERRORS = (
    duckdb.Error, BotoCoreError, ClientError, AzureError, httpx2.HTTPError, pa.ArrowException, OSError,
    ValueError,
)  # fmt: skip
PLACES = {"gdrive": GoogleDrive, "sharepoint": SharePoint}
MAX_FILES = 5000
READERS = {
    "read_csv": r"\.(csv|tsv)(\.gz|\.zst)?$",
    "read_json": r"\.(json|jsonl|ndjson)(\.gz|\.zst)?$",
    "read_parquet": r"\.(parquet|pq)$",
    "excel": r"\.(xlsx|xlsm|xlsb|xls|ods|gsheet)$",
}
# What tables here can't hold, and what they hold instead.
INSTEAD = {
    "UTINYINT": "INTEGER",
    "USMALLINT": "INTEGER",
    "UINTEGER": "BIGINT",
    "UBIGINT": "DECIMAL(20, 0)",
    "HUGEINT": "DECIMAL(38, 0)",
    "UHUGEINT": "DECIMAL(38, 0)",
    "TIMESTAMP_S": "TIMESTAMP",
    "TIMESTAMP_MS": "TIMESTAMP",
    "TIMESTAMP_NS": "TIMESTAMP",
    "TIME": "VARCHAR",
    "UUID": "VARCHAR",
    "INTERVAL": "VARCHAR",
    "JSON": "VARCHAR",
}


class Place(Protocol):
    """A bucket, a container or a folder in a drive."""

    scheme: str | None
    """None when DuckDB can't read there by itself."""
    bucket: str
    folder: str
    """The part of all names that people don't see. Empty, or with a / at the end."""

    def close(self) -> None: ...

    def secret(self) -> str:
        """The part of CREATE SECRET that lets DuckDB in."""

    def files(self, prefix: str) -> Iterator[tuple[str, int]]:
        """The names and sizes of the files that start with this."""

    def download(self, name: str, to: Path) -> None: ...


class S3:
    scheme = "s3"

    def __init__(self, remote: "Remote") -> None:
        self.remote = remote
        self.bucket, self.folder = _parts(remote)
        self.tls = remote.encryption != "none"
        self.host = remote.host if remote.port == (443 if self.tls else 80) else _with_port(remote)
        if remote.kind == "supabase_storage":
            # The storage is one of several services at the address of a project.
            self.host += "/storage/v1/s3"
        self.region = "us-east-1"
        self.amazon = remote.host.endswith((".amazonaws.com", ".amazonaws.com.cn"))
        if self.amazon:
            self.region = self._find_region()
        elif remote.kind == "gcs":
            self.region = "auto"
        self.client = self._client()

    def close(self) -> None:
        self.client.close()

    def _client(self):
        remote = self.remote
        return boto3.client(
            "s3",
            # Amazon has an address for each region, which the library finds itself.
            endpoint_url=None if self.amazon else f"http{'s' * self.tls}://{self.host}",
            aws_access_key_id=remote.username,
            aws_secret_access_key=remote.password,
            region_name=self.region,
            use_ssl=self.tls,
            config=Config(
                s3={"addressing_style": "auto" if self.amazon else "path"},
                signature_version="s3v4",
                connect_timeout=CONNECT_SECONDS,
                read_timeout=30,
                retries={"max_attempts": 2},
            ),
        )

    def _find_region(self) -> str:
        # Amazon says it in every answer about a bucket, also when it refuses.
        try:
            reply = self._client().head_bucket(Bucket=self.bucket)
        except ClientError as error:
            reply = error.response
        headers = reply.get("ResponseMetadata", {}).get("HTTPHeaders", {})
        return headers.get("x-amz-bucket-region", "us-east-1")

    def secret(self) -> str:
        parts = {
            "KEY_ID": text(self.remote.username),
            "SECRET": text(self.remote.password),
            "REGION": text(self.region),
        }
        if not self.amazon:
            parts |= {
                "ENDPOINT": text(self.host),
                "URL_STYLE": "'path'",
                "USE_SSL": str(self.tls).lower(),
            }
        return "TYPE s3, " + ", ".join(f"{name} {value}" for name, value in parts.items())

    def files(self, prefix: str) -> Iterator[tuple[str, int]]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            for found in page.get("Contents", []):
                yield found["Key"], found["Size"]

    def download(self, name: str, to: Path) -> None:
        self.client.download_file(self.bucket, name, str(to))


class Azure:
    scheme = "az"

    def __init__(self, remote: "Remote") -> None:
        self.bucket, self.folder = _parts(remote)
        tls = remote.encryption != "none"
        host = remote.host if tls and remote.port == 443 else _with_port(remote)
        address = f"http{'s' * tls}://{host}"
        if ".blob." not in remote.host:
            # An emulator has the account in its path.
            address += f"/{remote.username}"
        key = remote.password.strip()
        parts = {"BlobEndpoint": address, "AccountName": remote.username}
        if "sig=" in key:
            # A shared access signature, which can be for reading only.
            parts["SharedAccessSignature"] = key[key.rfind("?") + 1 :]
        else:
            parts["AccountKey"] = key
        if any(";" in value for value in parts.values()):
            raise ValueError("This account name or key can't be right.")
        self._access = ";".join(f"{name}={value}" for name, value in parts.items())
        self.client = ContainerClient.from_connection_string(
            self._access, self.bucket, connection_timeout=CONNECT_SECONDS, read_timeout=30, retry_total=1
        )

    def secret(self) -> str:
        return f"TYPE azure, CONNECTION_STRING {text(self._access)}"

    def close(self) -> None:
        self.client.close()

    def files(self, prefix: str) -> Iterator[tuple[str, int]]:
        for found in self.client.list_blobs(name_starts_with=prefix):
            yield found.name, found.size

    def download(self, name: str, to: Path) -> None:
        with to.open("wb") as file:
            self.client.download_blob(name).readinto(file)


def _parts(remote: "Remote") -> tuple[str, str]:
    bucket, _, folder = remote.database.strip("/").partition("/")
    return bucket, f"{folder}/" if folder else ""


def _with_port(remote: "Remote") -> str:
    return f"{remote.host}:{remote.port}"


def connect(remote: "Remote", minutes: float) -> "Session":
    try:
        place = {"azure": Azure, **PLACES}.get(remote.kind, S3)(remote)
        # Shows now whether the key works.
        next(iter(place.files(place.folder)), None)
        downloads = tempfile.TemporaryDirectory(prefix="lakedojo-")
        root = f"{place.scheme}://{place.bucket}/{place.folder}" if place.scheme else downloads.name
        con = make_engine(root, place)
    except ERRORS as error:
        raise ConnectionError(_message(error, remote.password)) from None
    return Session(remote, place, con, downloads)


def make_engine(root: str, place: Place | None = None) -> duckdb.DuckDBPyConnection:
    """A DuckDB of its own, because it knows a key that other queries must not use."""
    config = {"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"}
    if folder := os.environ.get("LAKEDOJO_DUCKDB_EXTENSIONS"):
        config["extension_directory"] = folder
    con = duckdb.connect(config=config)
    scheme = place.scheme if place else None
    if scheme:
        con.execute("LOAD azure" if scheme == "az" else "LOAD httpfs")
        con.execute(f"CREATE SECRET place ({place.secret()})")
    if scheme == "az" and Path("/etc/ssl/certs/ca-certificates.crt").exists():
        # Its other way to connect looks for certificates where this system has none.
        con.execute("SET azure_transport_option_type = 'curl'")
    con.execute("SET TimeZone = 'UTC'")
    con.execute("SET memory_limit = '2GB'")
    con.execute(f"SET temp_directory = {text(str(Path(tempfile.gettempdir()) / 'lakedojo-files'))}")
    con.execute(f"SET allowed_directories = [{text(root)}]")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


class Session:
    def __init__(
        self,
        remote: "Remote",
        place: Place,
        con: duckdb.DuckDBPyConnection,
        downloads: tempfile.TemporaryDirectory,
    ) -> None:
        self.name, self._password = remote.name, remote.password
        self.place, self.con, self._downloads = place, con, downloads
        self.bucket, self.folder = place.bucket, place.folder
        self._stopped = False

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_) -> None:
        self.con.close()
        self.place.close()
        self._downloads.cleanup()

    def cancel(self) -> None:
        self._stopped = True
        with suppress(duckdb.Error):
            self.con.interrupt()

    def tables(self) -> list[dict]:
        """The files, and for each folder with several of the same kind also all of them together."""
        found, groups = [], defaultdict(int)
        try:
            for path, _ in islice(self._files(""), MAX_FILES):
                if not (reader := _reader(path)):
                    continue
                folder, _, name = path.rpartition("/")
                short = re.sub(READERS[reader], "", name, flags=re.IGNORECASE)
                if not set("*?[#") & set(path):
                    found.append({"schema": folder, "name": name, "sql": path, "short": short})
                if reader != "excel":
                    groups[folder, name[len(short) :]] += 1
        except ERRORS as error:
            raise self._error(error) from error
        for (folder, ending), count in groups.items():
            if count > 1:
                name = f"*{ending}"
                short = folder.rpartition("/")[2] or self.bucket
                path = f"{folder}/{name}" if folder else name
                found.append({"schema": folder, "name": name, "sql": path, "short": short})
        return sorted(found, key=lambda one: (one["schema"], one["name"]))

    def _files(self, start: str) -> Iterator[tuple[str, int]]:
        for path, size in self.place.files(self.folder + start):
            if self._stopped:
                return
            if not path.endswith("/"):
                yield path[len(self.folder) :], size

    def first_rows(self, table: dict, count: int) -> pa.Table:
        # Each file is a part of its own.
        return pa.concat_tables(self.read(table["sql"], count))

    def read(self, query: str, limit: int | None = None) -> Iterator[pa.Table]:
        path, _, sheet = query.strip().strip("/").partition("#")
        reader = _reader(path)
        # DuckDB takes settings after a question mark, such as the address of another server.
        if not path or "?" in path or "\\" in path or ".." in path.split("/"):
            raise RemoteError(f"{self.name}: Write the path of a file, as in sales/2026.csv or sales/*.csv.")
        if not reader:
            raise RemoteError(
                f"{self.name}: The path must end with .csv, .tsv, .json, .parquet, .xlsx or .gsheet."
            )
        try:
            if reader == "excel":
                yield self._sheet(path, sheet).slice(0, limit)
                return
            options = ", union_by_name = true" if "*" in path else ""
            if reader == "read_csv":
                options += ", sample_size = 100000"
            if self.place.scheme:
                files = text(f"{self.place.scheme}://{self.bucket}/{self.folder}{path}")
            else:
                files = f"[{', '.join(text(str(file)) for file in self._download(path))}]"
            source = f"{reader}({files}{options})"
            columns = self.con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()
            select = ", ".join(readable(name, kind) for name, kind, *_ in columns)
            sql = f"SELECT {select} FROM {source}" + (f" LIMIT {limit}" if limit else "")
            parts = self.con.sql(sql).to_arrow_reader(BATCH)
            empty = True
            for part in parts:
                empty = False
                yield pa.Table.from_batches([part])
            if empty:
                yield parts.schema.empty_table()
        except ERRORS as error:
            raise self._error(error) from error

    def _sheet(self, path: str, sheet: str) -> pa.Table:
        if "*" in path:
            raise RemoteError(f"{self.name}: Read Excel files one by one, without * in the path.")
        size = next((size for name, size in self._files(path) if name == path), None)
        if size is None:
            raise RemoteError(f"{self.name}: There is no file {path}.")
        if size > EXCEL_BYTES:
            raise RemoteError(f"{self.name}: This workbook is too large. Save the sheet as a CSV file there.")
        file = Path(self._downloads.name) / "workbook"
        self.place.download(self.folder + path, file)
        try:
            return read_sheet(file, sheet or None)
        except LakeError as error:
            raise RemoteError(f"{self.name}: {error}") from None

    def _download(self, path: str) -> list[Path]:
        """Under names of our own, because those over there can be anything."""
        start = path.partition("*")[0]
        found = sorted(
            name for name, _ in islice(self._files(start), MAX_FILES) if PurePosixPath(name).full_match(path)
        )
        if not found:
            raise RemoteError(f"{self.name}: There is no file {path}.")
        files = []
        for number, name in enumerate(found):
            if self._stopped:
                break
            ending = re.search(READERS[_reader(name)], name, re.IGNORECASE)[0].lower()
            files.append(Path(self._downloads.name) / f"{number:05}{ending}")
            self.place.download(name, files[-1])
        return files

    def _error(self, error: Exception) -> RemoteError:
        return RemoteError(f"{self.name}: {_message(error, self._password)}")


def _reader(path: str) -> str | None:
    return next((r for r, ending in READERS.items() if re.search(ending, path, re.IGNORECASE)), None)


def readable(name: str, kind: str) -> str:
    column = quote(name)
    if kind.endswith("]") or kind.startswith(("STRUCT", "MAP", "UNION")):
        # Queries can take the JSON apart again.
        return f"CAST(to_json({column}) AS VARCHAR) AS {column}"
    if kind.startswith("ENUM"):
        return f"CAST({column} AS VARCHAR) AS {column}"
    return f"CAST({column} AS {INSTEAD[kind]}) AS {column}" if kind in INSTEAD else column


def _message(error: Exception, password: str) -> str:
    if isinstance(error, ClientError):
        about = error.response.get("Error", {})
        said = about.get("Message") or str(error)
        message = {
            "InvalidAccessKeyId": "The access key doesn't exist.",
            "SignatureDoesNotMatch": "The secret key is wrong.",
            "AccessDenied": "This key may not list the files in this folder.",
            "NoSuchBucket": "There is no bucket with this name.",
        }.get(about.get("Code", ""), said)
    elif isinstance(error, AzureError):
        code = getattr(error, "error_code", None) or ""
        message = {
            "AuthenticationFailed": "The storage account doesn't accept this key.",
            "AuthorizationFailure": "This key may not list the files in this container.",
            "AuthorizationPermissionMismatch": "This key may not list the files in this container.",
            "ContainerNotFound": "There is no container with this name.",
        }.get(str(getattr(code, "value", code)), str(getattr(error, "message", "") or error).split("\n")[0])
    elif isinstance(error, httpx2.HTTPError):
        message = f"Can't reach the service ({error})."
    else:
        message = str(error).split("\n\n")[0]
    # A signature can be part of an address.
    message = message.strip()
    return (message.replace(password, "…") if len(password) >= 8 else message) or type(error).__name__
