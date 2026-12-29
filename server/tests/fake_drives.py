"""Plays the parts of Google Drive and Microsoft Graph that LakeDojo uses, with the same files."""

import base64
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

FOLDER = "application/vnd.google-apps.folder"
SHEET = "application/vnd.google-apps.spreadsheet"


class FakeDrives:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.nodes = {"root0000000": {"name": "Reports", "parent": None, "content": None}}
        for path, content in files.items():
            parent = "root0000000"
            *folders, name = path.split("/")
            for folder in folders:
                parent = self._node(folder, parent, None)
            self._node(name, parent, content)
        self.private = rsa.generate_private_key(65537, 2048)
        self.busy = 0
        """So many of the next requests are refused, because there were too many."""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.answer(self, urlsplit(self.path))

            def do_POST(self):
                form = parse_qs(self.rfile.read(int(self.headers["content-length"])).decode())
                outer.sign_in(self, {name: values[0] for name, values in form.items()})

            def log_message(self, *_):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self._server.server_port}/"
        self.elsewhere = self.address.replace("127.0.0.1", "localhost")
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def google_key(self) -> str:
        private = self.private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        return json.dumps({"client_email": "lake@example.com", "private_key": private.decode()})

    def _node(self, name: str, parent: str, content: bytes | None) -> str:
        for key, node in self.nodes.items():
            if (node["name"], node["parent"]) == (name, parent):
                return key
        key = f"node{len(self.nodes):07}"
        self.nodes[key] = {"name": name, "parent": parent, "content": content}
        return key

    def _inside(self, parent: str) -> list[str]:
        return [key for key, node in self.nodes.items() if node["parent"] == parent]

    @staticmethod
    def reply(to, status: int, body, **headers) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        to.send_response(status)
        for name, value in headers.items():
            to.send_header(name, value)
        to.send_header("content-length", str(len(data)))
        to.end_headers()
        to.wfile.write(data)

    def sign_in(self, to, form: dict) -> None:
        if to.path == "/google-token":
            head, claims, signature = form["assertion"].split(".")
            padded = lambda part: base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))  # noqa: E731
            self.private.public_key().verify(
                padded(signature), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
            )
            assert json.loads(padded(claims))["scope"].endswith("drive.readonly")
        elif to.path != "/company.onmicrosoft.com/token":
            return self.reply(to, 400, {"error": "x", "error_description": "AADSTS90002: Tenant not found."})
        elif form["client_secret"] != "right-secret":
            return self.reply(to, 401, {"error": "x", "error_description": "AADSTS7000215: Invalid secret."})
        self.reply(to, 200, {"access_token": "token"})

    def answer(self, to, url) -> None:
        asked = {name: values[0] for name, values in parse_qs(url.query).items()}
        path = unquote(url.path)
        if path.startswith("/elsewhere/"):
            # Microsoft's download address holds its own permission, and must not get ours.
            assert "authorization" not in to.headers
            return self.reply(to, 200, self.nodes[path.removeprefix("/elsewhere/")]["content"])
        if to.headers["authorization"] != "Bearer token":
            return self.reply(to, 401, {"error": {"message": "no token"}})
        if self.busy:
            self.busy -= 1
            return self.reply(to, 429, {"error": {"message": "Too many"}}, **{"retry-after": "0"})
        if path.startswith("/google/"):
            return self._google(to, path.removeprefix("/google/"), asked)
        self._microsoft(to, path.removeprefix("/graph/"), asked)

    def _google(self, to, path: str, asked: dict) -> None:
        def file(key: str) -> dict:
            node = self.nodes[key]
            name, content = node["name"], node["content"]
            if content is None:
                return {"id": key, "name": name, "mimeType": FOLDER}
            if name.endswith(".gsheet"):
                return {"id": key, "name": name.removesuffix(".gsheet"), "mimeType": SHEET}
            return {"id": key, "name": name, "mimeType": "text/plain", "size": str(len(content))}

        if path == "files":
            found = self._inside(re.match(r"'([\w-]+)' in parents and trashed = false$", asked["q"])[1])
            # Two on each page.
            start = int(asked.get("pageToken", 0))
            page = {"files": [file(key) for key in found[start : start + 2]]}
            if start + 2 < len(found):
                page["nextPageToken"] = str(start + 2)
            return self.reply(to, 200, page)
        key = path.split("/")[1]
        if key not in self.nodes:
            return self.reply(to, 404, {"error": {"message": f"File not found: {key}."}})
        if path.endswith("/export"):
            assert asked["mimeType"].endswith("spreadsheetml.sheet")
        elif asked.get("alt") != "media":
            return self.reply(to, 200, file(key))
        self.reply(to, 200, self.nodes[key]["content"])

    def _microsoft(self, to, path: str, asked: dict) -> None:
        if path == "sites/company.sharepoint.com:/sites/Finance":
            return self.reply(to, 200, {"id": "company,1,2"})
        if path == "sites/company,1,2/drives":
            library = {"name": "Documents", "webUrl": f"{self.address}sites/Finance/Shared%20Documents"}
            return self.reply(to, 200, {"value": [library | {"id": "drive1"}]})
        if path == "drives/drive1/root:/My reports":
            return self.reply(to, 200, {"id": "root0000000"})
        if match := re.fullmatch(r"drives/drive1/items/(\w+)/(children|content)", path):
            key, what = match.groups()
            if what == "content":
                return self.reply(to, 302, b"", location=f"{self.elsewhere}elsewhere/{key}")
            found, start = self._inside(key), int(asked.get("$skip", 0))
            page = {"value": [self._item(one) for one in found[start : start + 2]]}
            if start + 2 < len(found):
                page["@odata.nextLink"] = f"{self.address}graph/{path}?$skip={start + 2}"
            return self.reply(to, 200, page)
        self.reply(to, 404, {"error": {"code": "itemNotFound", "message": "Item not found"}})

    def _item(self, key: str) -> dict:
        node = self.nodes[key]
        item = {"id": key, "name": node["name"], "size": len(node["content"] or b"")}
        return item | ({"folder": {}} if node["content"] is None else {"file": {}})
