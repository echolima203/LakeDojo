"""Folders in Google Drive, SharePoint and OneDrive for Business, as places for remote_storage.py.

LakeDojo signs in as itself and not as a person: with a service account at Google, and with an
app registration at Microsoft. So it sees only what was shared with it, and no job stops
working because somebody left.
"""

import re
import time
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit

import httpx2

from . import google_account
from .remote_base import CONNECT_SECONDS

if TYPE_CHECKING:
    from .remote import Remote

GOOGLE_DRIVE = "https://www.googleapis.com/drive/v3/"
GOOGLE_FOLDER = "application/vnd.google-apps.folder"
GOOGLE_SHEET = "application/vnd.google-apps.spreadsheet"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MICROSOFT_TOKEN = "https://login.microsoftonline.com/{}/oauth2/v2.0/token"
MICROSOFT_GRAPH = "https://graph.microsoft.com/v1.0/"

MAX_FOLDERS = 500
MAX_BYTES = 2_000_000_000


class DriveError(ValueError):
    """What to tell the person."""


class _Drive:
    """What both have in common: a folder is searched level by level, and files are downloaded."""

    scheme = None
    """DuckDB can't read from here by itself."""
    folder = ""

    def __init__(self, base: str) -> None:
        self.web = httpx2.Client(base_url=base, timeout=httpx2.Timeout(CONNECT_SECONDS, read=60))
        self._where: dict[str, dict] = {}

    def close(self) -> None:
        self.web.close()

    def _ask(self, method: str, url: str, **more) -> httpx2.Response:
        for wait in (1, 5, None):
            reply = self.web.request(method, url, **more)
            if reply.status_code not in (429, 503) or wait is None:
                break
            asked = reply.headers.get("retry-after", "")
            time.sleep(min(15, max(wait, int(asked) if asked.isdecimal() else 0)))
        if reply.status_code >= 400:
            raise DriveError(self._problem(reply))
        return reply

    def _problem(self, reply: httpx2.Response) -> str:
        try:
            error = reply.json().get("error_description") or reply.json()["error"]
            return str(error["message"] if isinstance(error, dict) else error).split("\r\n")[0]
        except (ValueError, LookupError, TypeError, AttributeError):
            return f"{reply.url.host} answered with an error ({reply.status_code})."

    def files(self, prefix: str) -> Iterator[tuple[str, int]]:
        folders, looked = deque([("", self.root)]), 0
        while folders and looked < MAX_FOLDERS:
            path, folder = folders.popleft()
            looked += 1
            for name, is_folder, size, found in self._children(folder):
                name = path + name.replace("/", "_")
                if is_folder:
                    # Only those that can lead to what was asked for.
                    if name.startswith(prefix) or prefix.startswith(f"{name}/"):
                        folders.append((f"{name}/", found))
                elif name.startswith(prefix) and name not in self._where:
                    self._where[name] = found
                    yield name, size
                elif name.startswith(prefix) and self._where[name] == found:
                    yield name, size

    def download(self, name: str, to: Path) -> None:
        done = 0
        with (
            self.web.stream("GET", self._address(self._where[name]), follow_redirects=True) as reply,
            to.open("wb") as file,
        ):
            if reply.status_code >= 400:
                reply.read()
                raise DriveError(f"{name}: {self._problem(reply)}")
            for part in reply.iter_bytes():
                done += len(part)
                if done > MAX_BYTES:
                    raise DriveError(f"{name} is too large to read from here.")
                file.write(part)


class GoogleDrive(_Drive):
    """A folder that was shared with a service account. A Google Sheet is read as a workbook."""

    def __init__(self, remote: "Remote") -> None:
        super().__init__(GOOGLE_DRIVE)
        try:
            form = google_account.sign_in_form(
                remote.password, remote.username, "https://www.googleapis.com/auth/drive.readonly"
            )
        except ValueError as error:
            raise DriveError(str(error)) from None
        account = remote.username
        token = self._ask("POST", google_account.TOKEN, data=form).json()["access_token"]
        self.web.headers["authorization"] = f"Bearer {token}"
        found = re.search(r"/(?:folders|d)/([\w-]{10,})", remote.database)
        place = found[1] if found else remote.database.strip()
        if not re.fullmatch(r"[\w-]{10,}", place):
            raise DriveError("Enter the link of the folder, as your browser shows it.")
        try:
            self.root = self._ask(
                "GET",
                f"files/{place}",
                params={"fields": "id,name,mimeType,size", "supportsAllDrives": "true"},
            ).json()
        except DriveError as error:
            if "not found" in str(error).lower():
                raise DriveError(f"There is no such folder, or it is not shared with {account}.") from None
            raise
        self.bucket = self.root["name"]

    def _children(self, folder: dict) -> Iterator[tuple[str, bool, int, dict]]:
        if folder["mimeType"] != GOOGLE_FOLDER:
            # The link was of one file.
            yield self._described(folder)
            return
        asked = {
            "q": f"'{folder['id']}' in parents and trashed = false",
            "fields": "nextPageToken,files(id,name,mimeType,size)",
            "orderBy": "name,modifiedTime desc",
            "pageSize": "1000",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        while True:
            page = self._ask("GET", "files", params=asked).json()
            yield from map(self._described, page.get("files", []))
            if not page.get("nextPageToken"):
                return
            asked["pageToken"] = page["nextPageToken"]

    @staticmethod
    def _described(file: dict) -> tuple[str, bool, int, dict]:
        # The same ending as Google's own program for the desktop gives them.
        name = file["name"] + (".gsheet" if file["mimeType"] == GOOGLE_SHEET else "")
        return name, file["mimeType"] == GOOGLE_FOLDER, int(file.get("size") or 0), file

    def _address(self, file: dict) -> str:
        if file["mimeType"] == GOOGLE_SHEET:
            return f"files/{file['id']}/export?mimeType={quote(XLSX, safe='')}"
        return f"files/{file['id']}?alt=media&supportsAllDrives=true"

    def _problem(self, reply: httpx2.Response) -> str:
        message = super()._problem(reply)
        if "too large to be exported" in message:
            return "Google exports sheets only up to 10 MB. Save this one as a CSV file in the folder."
        if "invalid_grant" in message or "Invalid JWT" in message:
            return "Google doesn't accept this key. It may have been deleted."
        return message


class SharePoint(_Drive):
    """A folder in a document library of a site, or in someone's OneDrive for Business."""

    def __init__(self, remote: "Remote") -> None:
        super().__init__(MICROSOFT_GRAPH)
        host, path = _address_of(remote)
        app, _, tenant = remote.username.partition("@")
        # A company's first domain has the same name as its SharePoint.
        tenant = tenant or f"{host.split('.')[0].removesuffix('-my')}.onmicrosoft.com"
        form = {
            "grant_type": "client_credentials",
            "client_id": app,
            "client_secret": remote.password,
            "scope": "https://graph.microsoft.com/.default",
        }
        token = self._ask("POST", MICROSOFT_TOKEN.format(quote(tenant, safe="")), data=form).json()
        self.web.headers["authorization"] = f"Bearer {token['access_token']}"
        parts = [part for part in path.split("/") if part]
        count = 2 if parts and parts[0].lower() in ("sites", "teams", "personal") else 0
        site, rest = "/".join(parts[:count]), parts[count:]
        found = self._ask("GET", f"sites/{host}:/{quote(site)}" if site else f"sites/{host}").json()
        drives = self._ask("GET", f"sites/{found['id']}/drives").json()["value"]
        if not rest:
            names = ", ".join(drive["name"] for drive in drives)
            raise DriveError(f"Add the document library to the address. This site has: {names}.")
        drive = next((d for d in drives if rest[0].lower() in _names(d)), None)
        if not drive:
            names = ", ".join(drive["name"] for drive in drives)
            raise DriveError(f"There is no document library {rest[0]} in this site. It has: {names}.")
        self.drive = drive["id"]
        inside = "/".join(rest[1:])
        self.root = self._ask(
            "GET", f"drives/{self.drive}/root" + (f":/{quote(inside)}" if inside else "")
        ).json()
        self.bucket = rest[-1]

    def _children(self, folder: dict) -> Iterator[tuple[str, bool, int, dict]]:
        url = f"drives/{self.drive}/items/{folder['id']}/children?$top=999&$select=id,name,size,folder"
        while url:
            page = self._ask("GET", url).json()
            for file in page["value"]:
                kept = {"id": file["id"]}
                yield file["name"], "folder" in file, file.get("size", 0), kept
            url = page.get("@odata.nextLink")
            if url and not url.startswith(MICROSOFT_GRAPH):
                raise DriveError("Microsoft gave an address that can't be right.")

    def _address(self, file: dict) -> str:
        return f"drives/{self.drive}/items/{file['id']}/content"

    def _problem(self, reply: httpx2.Response) -> str:
        message = super()._problem(reply)
        for code, meaning in {
            "AADSTS7000215": "The client secret is wrong. Enter its value, not its ID.",
            "AADSTS7000222": "The client secret has expired. Make a new one in Microsoft Entra.",
            "AADSTS700016": "This company has no app with this application ID.",
            "AADSTS90002": "This company is not known. Add @ and its tenant ID to the application ID.",
        }.items():
            if code in message:
                return meaning
        if reply.status_code in (401, 403) and "AADSTS" not in message:
            return "This app may not read here. Give it the permission Sites.Selected or Sites.Read.All."
        if reply.status_code == 404:
            return "This site or folder does not exist, or the app may not see it."
        return message


def _address_of(remote: "Remote") -> tuple[str, str]:
    """People paste the address of their browser, or type the parts."""
    given = remote.database.strip()
    if given.lower().startswith("https://"):
        parts = urlsplit(given)
        host, path = parts.hostname or "", unquote(parts.path)
        # What a browser shows when a folder is open.
        if inside := re.search(r"(?:^|&)id=([^&]+)", parts.query):
            path = unquote(inside[1])
        path = re.sub(r"^/:\w:/r/", "/", path)
        path = re.sub(r"/Forms/[^/]+\.aspx$", "", path)
    else:
        host, _, path = given.partition("/")
    if not re.fullmatch(r"[\w-]+\.sharepoint\.(com|us|de|cn)", host):
        raise DriveError("Enter the address of the folder, such as https://company.sharepoint.com/sites/....")
    return host, path


def _names(drive: dict) -> set[str]:
    """A library is "Documents" on the page and "Shared Documents" in the address."""
    return {drive["name"].lower(), unquote(drive.get("webUrl", "").rstrip("/").rpartition("/")[2]).lower()}
