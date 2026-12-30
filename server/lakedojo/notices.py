"""Tells people that a job failed or that an alert went off: in LakeDojo, by email and in channels.

Other people read a channel, so an error message, which can quote a value from a table, only goes to
the person it is about.
"""

import logging
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from typing import Annotated, Literal

import httpx2
import psycopg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from .api import Admin, Db, Email, User
from .lake import LakeError

router = APIRouter(prefix="/api")

KEEP = 200
SHOWN = 100
SECONDS = 20
TRY_AGAIN = (0, 10, 60)
MAX_CHANNELS = 10

log = logging.getLogger("lakedojo")

Line = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^\x00-\x1f]+$")
]
WebAddress = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=2000, pattern=r"^https?://[^\s\x00-\x1f]+$")
]


class Notify(BaseModel):
    """Who hears of it, apart from the person's own list in LakeDojo."""

    mail: bool = True
    channels: Annotated[list[int], Field(max_length=MAX_CHANNELS)] = []
    good: bool = False
    """Also when a job is done, or when a number is fine again."""


class NotSent(Exception):
    def __init__(self, message: str, again: bool = True) -> None:
        super().__init__(message)
        self.again = again


class Notices:
    def __init__(self, state) -> None:
        self.state = state

    def tell(
        self,
        user_id: int,
        notify: dict,
        title: str,
        text: str,
        path: str,
        private: str = "",
        good: bool = False,
        workspace: int | None = None,
    ) -> None:
        """`private` is only for the person, not for a channel. `workspace` is where the page of
        `path` is, when it is in one."""
        settings = Notify.model_validate(notify)
        title = " ".join(title.replace("\x00", "").split())[:300]
        text, private = text.replace("\x00", ""), private.replace("\x00", "")[-2000:]
        whole = "\n\n".join(part for part in (text, private) if part)
        with self.state.pool.connection() as db:
            user = db.execute("SELECT email FROM users WHERE id = %s AND active", [user_id]).fetchone()
            if not user:
                return
            db.execute(
                """INSERT INTO notices (user_id, title, text, path, good, workspace_id)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [user_id, title, whole, path, good, workspace],
            )
            db.execute(
                """DELETE FROM notices WHERE id IN
                   (SELECT id FROM notices WHERE user_id = %s ORDER BY id DESC OFFSET %s)""",
                [user_id, KEEP],
            )
            has_mail = db.execute("SELECT FROM mail_settings").fetchone() is not None
            channels = db.execute(
                "SELECT id FROM channels WHERE id = ANY(%s)", [settings.channels]
            ).fetchall()
        if workspace is not None:
            # The link opens that workspace, wherever the person last worked.
            path += f"?workspace={workspace}"
        if settings.mail and has_mail:
            self._launch(self.send_mail, "mail_settings", "one", True, user["email"], title, whole, path)
        for channel in channels:
            self._launch(self.send_to, "channels", "id", channel["id"], title, text, path)

    def _launch(self, send, table: str, key: str, which, *what) -> None:
        threading.Thread(target=self._send, args=[send, table, key, which, *what], daemon=True).start()

    def _send(self, send, table: str, key: str, which, *what) -> None:
        problem = None
        for wait in TRY_AGAIN:
            time.sleep(wait)
            try:
                send(*what) if table == "mail_settings" else send(which, *what)
                problem = None
                break
            except (NotSent, LakeError) as error:
                problem = str(error)
                if not getattr(error, "again", False):
                    break
            except Exception:
                log.exception("Could not send a notification")
                problem = "Something went wrong on the server."
                break
        # An admin sees it on the page with the settings.
        with self.state.pool.connection() as db:
            db.execute(f"UPDATE {table} SET problem = %s WHERE {key} = %s", [problem, which])

    def link(self, path: str) -> str:
        with self.state.pool.connection() as db:
            found = db.execute("SELECT address FROM own_address").fetchone()
        return found["address"].rstrip("/") + path if found else ""

    def send_mail(self, to: str, title: str, text: str, path: str, html: str = "") -> None:
        with self.state.pool.connection() as db:
            mail = db.execute("SELECT * FROM mail_settings").fetchone()
        if not mail:
            return
        message = EmailMessage()
        message["Subject"], message["From"], message["To"] = title, mail["sender"], to
        message.set_content("\n\n".join(part for part in (text, path and self.link(path)) if part))
        if html:
            message.add_alternative(html, subtype="html")
        password = self.state.vault.unlock(mail["password"]) if mail["password"] else ""
        safe = ssl.create_default_context()
        try:
            if mail["encryption"] == "tls":
                server = smtplib.SMTP_SSL(mail["host"], mail["port"], timeout=SECONDS, context=safe)
            else:
                server = smtplib.SMTP(mail["host"], mail["port"], timeout=SECONDS)
            with server:
                if mail["encryption"] == "starttls":
                    server.starttls(context=safe)
                if mail["username"]:
                    server.login(mail["username"], password)
                server.send_message(message)
        except smtplib.SMTPAuthenticationError:
            raise NotSent("The mail server does not accept this user name and password.", False) from None
        except smtplib.SMTPNotSupportedError:
            raise NotSent("The mail server does not offer this encryption or sign-in.", False) from None
        except smtplib.SMTPRecipientsRefused:
            raise NotSent(f"The mail server does not accept the address {to}.", False) from None
        except smtplib.SMTPSenderRefused:
            raise NotSent(f"The mail server does not let LakeDojo send as {mail['sender']}.", False) from None
        except ssl.SSLCertVerificationError:
            raise NotSent(
                "The certificate of the mail server is not valid for this address.", False
            ) from None
        except smtplib.SMTPException as error:
            raise NotSent(f"The mail server refused the message: {str(error)[:300]}") from None
        except (OSError, UnicodeError) as error:
            raise NotSent(f"Can't reach the mail server {mail['host']}: {error}") from None

    def send_to(self, channel_id: int, title: str, text: str, path: str) -> None:
        with self.state.pool.connection() as db:
            channel = db.execute("SELECT * FROM channels WHERE id = %s", [channel_id]).fetchone()
        if not channel:
            return
        body = as_json(channel["kind"], title, text, self.link(path))
        try:
            reply = httpx2.post(self.state.vault.unlock(channel["address"]), json=body, timeout=SECONDS)
        except (httpx2.HTTPError, httpx2.InvalidURL):
            raise NotSent("This address can't be reached.") from None
        if reply.status_code >= 300:
            busy = reply.status_code == 429 or reply.status_code >= 500
            said = " ".join(reply.text.split())[:200]
            raise NotSent(f"The service answered {reply.status_code}{': ' + said if said else ''}.", busy)
        if "HTTP error 429" in reply.text:  # how Teams says it
            raise NotSent("Teams gets too many messages at the moment.")


def as_json(kind: str, title: str, text: str, link: str) -> dict:
    if kind == "slack":
        # https://docs.slack.dev/messaging/formatting-message-text
        title, text = (
            part.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for part in (title, text)
        )
        return {"text": "\n".join(part for part in (f"*{title}*", text, link and f"<{link}|Open>") if part)}
    if kind == "teams":
        # Workflows in Teams take an adaptive card. Its text is Markdown, so names stay as they are.
        def block(value: str, **more) -> dict:
            plain = "".join("\\" + c if c in "\\`*_[]()#" else c for c in value)
            return {"type": "TextBlock", "text": plain, "wrap": True, **more}

        body = [block(title, weight="Bolder", size="Medium"), *([block(text)] if text else [])]
        action = [{"type": "Action.OpenUrl", "title": "Open", "url": link}] if link else []
        card = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.2",
            "body": body,
            "actions": action,
        }
        kind = "application/vnd.microsoft.card.adaptive"
        return {
            "type": "message",
            "attachments": [{"contentType": kind, "contentUrl": None, "content": card}],
        }
    return {"title": title, "text": text, "link": link}


@router.get("/notices")
def list_notices(user: User, db: Db):
    return db.execute(
        """SELECT n.id, title, text, path, good, n.created_at, seen, workspace_id, w.name AS workspace
           FROM notices n LEFT JOIN workspaces w ON w.id = workspace_id
           WHERE user_id = %s ORDER BY n.id DESC LIMIT %s""",
        [user["id"], SHOWN],
    ).fetchall()


@router.get("/notices/new")
def count_new(user: User, db: Db):
    return db.execute(
        "SELECT count(*) AS new FROM notices WHERE user_id = %s AND NOT seen", [user["id"]]
    ).fetchone()


class Seen(BaseModel):
    up_to: int


@router.post("/notices/seen", status_code=204)
def mark_seen(seen: Seen, user: User, db: Db):
    db.execute("UPDATE notices SET seen = true WHERE user_id = %s AND id <= %s", [user["id"], seen.up_to])


class MailSettings(BaseModel):
    host: Line
    port: Annotated[int, Field(ge=1, le=65535)]
    encryption: Literal["starttls", "tls", "none"]
    username: Annotated[str, StringConstraints(max_length=255, pattern=r"^[^\x00-\x1f]*$")] = ""
    password: Annotated[str, StringConstraints(max_length=1000, pattern=r"^[^\x00-\x1f]*$")] | None = None
    """None keeps the one that is saved."""
    sender: Email
    address: WebAddress


MAIL = """SELECT host, port, encryption, username, password IS NOT NULL AS has_password, sender, problem
          FROM mail_settings"""


@router.get("/notifications")
def show_settings(_: Admin, db: Db):
    own = db.execute("SELECT address FROM own_address").fetchone()
    return {
        "mail": db.execute(MAIL).fetchone(),
        "address": own and own["address"],
        "channels": db.execute(
            "SELECT id, name, kind, problem FROM channels ORDER BY lower(name)"
        ).fetchall(),
    }


@router.get("/notifications/choices")
def show_choices(_: User, db: Db):
    """What people can choose for their jobs and alerts."""
    return {
        "mail": db.execute("SELECT FROM mail_settings").fetchone() is not None,
        "channels": db.execute("SELECT id, name, kind FROM channels ORDER BY lower(name)").fetchall(),
    }


def save_address(db: psycopg.Connection, address: str) -> None:
    db.execute(
        """INSERT INTO own_address (address) VALUES (%s)
           ON CONFLICT (one) DO UPDATE SET address = excluded.address""",
        [address],
    )


@router.put("/notifications/mail", status_code=204)
def change_mail(new: MailSettings, _: Admin, db: Db, request: Request):
    before = db.execute("SELECT host, port, encryption, password FROM mail_settings").fetchone()
    password = request.app.state.vault.lock(new.password) if new.password else None
    if new.username and not password:
        same = before and (before["host"], before["port"], before["encryption"]) == (
            new.host, new.port, new.encryption,
        )  # fmt: skip
        if not same or not before["password"]:
            # Otherwise the saved password could be sent to another server.
            raise HTTPException(422, "Enter the password for this mail server.")
        password = before["password"]
    save_address(db, new.address)
    db.execute("DELETE FROM mail_settings")
    db.execute(
        """INSERT INTO mail_settings (host, port, encryption, username, password, sender)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        [new.host, new.port, new.encryption, new.username, password, new.sender],
    )


@router.delete("/notifications/mail", status_code=204)
def stop_mail(_: Admin, db: Db):
    db.execute("DELETE FROM mail_settings")


class NewChannel(BaseModel):
    name: Line
    kind: Literal["slack", "teams", "other"]
    url: WebAddress
    address: WebAddress
    """Of LakeDojo itself, for the links."""


@router.post("/notifications/channels", status_code=201)
def add_channel(new: NewChannel, _: Admin, db: Db, request: Request):
    save_address(db, new.address)
    try:
        return db.execute(
            "INSERT INTO channels (name, kind, address) VALUES (%s, %s, %s) RETURNING id, name, kind",
            [new.name, new.kind, request.app.state.vault.lock(new.url)],
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "There is a channel with this name already.") from None


@router.delete("/notifications/channels/{channel_id}", status_code=204)
def delete_channel(channel_id: int, _: Admin, db: Db):
    db.execute("DELETE FROM channels WHERE id = %s", [channel_id])


HELLO = ("Hello from LakeDojo", "This is a test. Messages about jobs and alerts will look like this.")


def try_now(request: Request, send, *what) -> None:
    try:
        send(*what)
    except (NotSent, LakeError) as problem:
        raise HTTPException(422, str(problem)) from None


@router.post("/notifications/mail/test", status_code=204)
def test_mail(user: Admin, request: Request):
    try_now(request, request.app.state.notices.send_mail, user["email"], *HELLO, "/")
    with request.app.state.pool.connection() as db:
        db.execute("UPDATE mail_settings SET problem = NULL")


@router.post("/notifications/channels/{channel_id}/test", status_code=204)
def test_channel(channel_id: int, _: Admin, request: Request):
    try_now(request, request.app.state.notices.send_to, channel_id, *HELLO, "/")
    with request.app.state.pool.connection() as db:
        db.execute("UPDATE channels SET problem = NULL WHERE id = %s", [channel_id])
