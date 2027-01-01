"""Company single sign-on: people sign in at the company's own sign-in page, with OpenID Connect.

Microsoft Entra ID, Google, Okta, Keycloak and others speak it. An admin enters three things, as in
Databricks: the issuer address, the client ID and the client secret. Turning it on is a test sign-in,
so that a mistake there locks nobody out. Admins of LakeDojo always keep their passwords.
"""

import base64
import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import quote, urlencode, urlsplit

import httpx2
import jwt
import psycopg
from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StringConstraints

from .api import Admin, Db, set_member, start_session
from .lake import LakeError
from .security import new_token

router = APIRouter(prefix="/api/sso")
log = logging.getLogger(__name__)

FLOW_COOKIE = "lakedojo_sso"
FLOW_MINUTES = 10
MAX_FLOWS = 1000
KEEP_SECONDS = 300
# Never "none", and never one where the client secret would be the key.
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]
WAIT = httpx2.Timeout(10)

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Domain = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_lower=True, max_length=253, pattern=r"^[^@\s/]+\.[^@\s/]+$"),
]


class SsoSettings(BaseModel):
    issuer: Short
    client_id: Short
    client_secret: Annotated[str, StringConstraints(max_length=2000)] | None = None
    """Nothing keeps the one that is stored."""
    label: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = ""
    claim: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60, pattern=r"^[\w.:/-]*$")] = (
        ""
    )
    create_accounts: bool = False
    domains: Annotated[list[Domain], Field(max_length=50)] = []
    new_workspace: int | None = None
    new_role: Literal["editor", "viewer"] = "viewer"
    passwords: Literal["all", "admins"] = "all"


class SsoError(Exception):
    """`code` is for the person at the sign-in page, who learns little. The text is for the admin."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


@dataclass
class Provider:
    issuer: str
    authorize: str
    token: str
    keys_address: str
    keys: dict
    basic: bool
    read_at: float


@dataclass
class Flow:
    """One sign-in that is on its way to the identity provider and back."""

    browser: bytes
    nonce: str
    verifier: str
    redirect: str
    test_by: int | None
    started: float


class Flows:
    def __init__(self, clock=time.monotonic) -> None:
        self._flows: dict[str, Flow] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def start(self, redirect: str, test_by: int | None = None) -> tuple[str, str, Flow]:
        """The state for the address, what the browser keeps, and the flow."""
        state, browser = new_token(), new_token()
        flow = Flow(_hash(browser), new_token(), new_token() + new_token(), redirect, test_by, self._clock())
        with self._lock:
            old = self._clock() - FLOW_MINUTES * 60
            for key in [key for key, one in self._flows.items() if one.started < old]:
                del self._flows[key]
            while len(self._flows) >= MAX_FLOWS:
                del self._flows[next(iter(self._flows))]
            self._flows[state] = flow
        return state, browser, flow

    def take(self, state: str | None, browser: str | None) -> Flow | None:
        """Works once, and only in the browser that started it."""
        with self._lock:
            flow = self._flows.get(state or "")
            if not flow or not browser or flow.browser != _hash(browser):
                return None
            del self._flows[state]
        return flow if self._clock() - flow.started < FLOW_MINUTES * 60 else None


def _hash(text: str) -> bytes:
    return hashlib.sha256(text.encode()).digest()


_providers: dict[str, Provider] = {}


def http_allowed() -> bool:
    return os.environ.get("LAKEDOJO_SSO_ALLOW_HTTP") == "true"


def check_address(address: str, what: str) -> str:
    parts = urlsplit(address)
    schemes = ("https", "http") if http_allowed() else ("https",)
    if parts.scheme not in schemes or not parts.hostname or parts.username or parts.fragment:
        raise SsoError("failed", f"{what} must be an address that starts with https://.")
    return address


def provider(issuer: str, fresh: bool = False) -> Provider:
    """What the identity provider says about itself, and its keys. Kept for a few minutes."""
    known = _providers.get(issuer)
    if known and not fresh and time.monotonic() - known.read_at < KEEP_SECONDS:
        return known
    check_address(issuer, "The issuer address")
    try:
        with httpx2.Client(timeout=WAIT) as client:
            about = _json(client.get(issuer.rstrip("/") + "/.well-known/openid-configuration"))
            if str(about.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
                raise SsoError(
                    "failed",
                    f"This address describes another issuer: {str(about.get('issuer'))[:200]}. "
                    "Enter that one, if it is yours.",
                )
            for part in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                check_address(str(about.get(part, "")), f"The identity provider's {part}")
            keys = _json(client.get(about["jwks_uri"]))
    except httpx2.HTTPError as error:
        raise SsoError(
            "failed", f"LakeDojo can't reach the identity provider at this address ({type(error).__name__})."
        ) from None
    methods = about.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    found = Provider(
        about["issuer"],
        about["authorization_endpoint"],
        about["token_endpoint"],
        about["jwks_uri"],
        keys,
        "client_secret_basic" in methods,
        time.monotonic(),
    )
    _providers[issuer] = found
    return found


def _json(reply: httpx2.Response) -> dict:
    if reply.status_code != 200:
        raise SsoError(
            "failed",
            f"The identity provider answered {reply.status_code} at {str(reply.url)[:200]}. "
            "Check the issuer address.",
        )
    try:
        content = reply.json()
    except ValueError:
        content = None
    if not isinstance(content, dict):
        raise SsoError("failed", f"{str(reply.url)[:200]} is not an OpenID Connect address.")
    return content


def read_settings(db: psycopg.Connection) -> dict:
    return db.execute("SELECT * FROM sso").fetchone()


def shown(settings: dict) -> dict:
    """For the admin's page. The secret stays here."""
    hidden = {"one", "client_secret"}
    return {key: value for key, value in settings.items() if key not in hidden} | {
        "has_secret": settings["client_secret"] is not None
    }


def own_address(request: Request) -> str:
    """Where people reach LakeDojo, as this browser sees it."""
    scheme = "https" if os.environ.get("LAKEDOJO_HTTPS") == "true" else request.url.scheme
    return f"{scheme}://{request.headers.get('host', '')}"


@router.get("")
def show(_: Admin, db: Db):
    return shown(read_settings(db))


@router.put("")
def change(new: SsoSettings, _: Admin, db: Db, request: Request):
    """Saves. When it is another identity provider or another client, it is off until a test worked."""
    old = read_settings(db)
    if new.issuer:
        try:
            check_address(new.issuer, "The issuer address")
        except SsoError as error:
            raise HTTPException(422, str(error)) from None
    other = (new.issuer, new.client_id) != (old["issuer"], old["client_id"]) or new.client_secret is not None
    if (
        new.new_workspace is not None
        and not db.execute("SELECT id FROM workspaces WHERE id = %s", [new.new_workspace]).fetchone()
    ):
        raise HTTPException(422, "This workspace does not exist.")
    secret = (
        old["client_secret"] if new.client_secret is None else request.app.state.vault.lock(new.client_secret)
    )
    if new.issuer != old["issuer"]:
        # For another identity provider the same person is someone else.
        db.execute("UPDATE users SET sso_subject = NULL WHERE sso_subject IS NOT NULL")
    db.execute(
        """UPDATE sso SET issuer = %s, client_id = %s, client_secret = %s, label = %s, claim = %s,
               create_accounts = %s, domains = %s, new_workspace = %s, new_role = %s, passwords = %s,
               enabled = enabled AND %s, last_test = CASE WHEN %s THEN last_test END""",
        [
            new.issuer,
            new.client_id,
            secret,
            new.label,
            new.claim or "email",
            new.create_accounts,
            sorted(set(new.domains)),
            new.new_workspace,
            new.new_role,
            new.passwords,
            not other,
            not other,
        ],
    )
    return shown(read_settings(db))


@router.post("/off")
def turn_off(_: Admin, db: Db):
    db.execute("UPDATE sso SET enabled = false")
    return shown(read_settings(db))


@router.get("/sign-in")
def for_sign_in_page(db: Db):
    """What everyone may know before they sign in."""
    settings = read_settings(db)
    if not settings["enabled"]:
        return {"on": False}
    return {"on": True, "label": settings["label"], "passwords": settings["passwords"]}


def _to_provider(request: Request, settings: dict, response: Response, test_by: int | None = None) -> str:
    """Starts a sign-in and gives the address at the identity provider where it goes on."""
    if not settings["issuer"] or not settings["client_id"] or settings["client_secret"] is None:
        raise SsoError("failed", "Enter the issuer address, the client ID and the client secret first.")
    there = provider(settings["issuer"])
    redirect = own_address(request) + "/api/sso/callback"
    state, browser, flow = request.app.state.sso_flows.start(redirect, test_by)
    response.set_cookie(
        FLOW_COOKIE,
        browser,
        max_age=FLOW_MINUTES * 60,
        path="/api/sso",
        httponly=True,
        # Lax, because the way back starts at the identity provider's site.
        samesite="lax",
        secure=os.environ.get("LAKEDOJO_HTTPS") == "true",
    )
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow.verifier.encode()).digest()).rstrip(b"=")
    question = {
        "response_type": "code",
        "client_id": settings["client_id"],
        "redirect_uri": redirect,
        "scope": "openid email profile",
        "state": state,
        "nonce": flow.nonce,
        "code_challenge": challenge.decode(),
        "code_challenge_method": "S256",
    }
    return there.authorize + ("&" if "?" in there.authorize else "?") + urlencode(question)


@router.post("/test")
def test(me: Admin, db: Db, request: Request, response: Response):
    """The admin signs in at the identity provider. When that works, single sign-on is on."""
    try:
        return {"address": _to_provider(request, read_settings(db), response, test_by=me["id"])}
    except SsoError as error:
        raise HTTPException(400, str(error)) from None


@router.get("/start")
def start(db: Db, request: Request):
    settings = read_settings(db)
    if not settings["enabled"]:
        return RedirectResponse("/?sso=failed", 303)
    response = RedirectResponse("/", 303)
    try:
        response.headers["location"] = _to_provider(request, settings, response)
    except SsoError as error:
        log.warning("Single sign-on could not start: %s", error)
        return RedirectResponse("/?sso=failed", 303)
    return response


def claims_of(settings: dict, secret: str, flow: Flow, code: str) -> dict:
    """Swaps the code for what the identity provider says about the person, and checks its signature."""
    there = provider(settings["issuer"])
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": flow.redirect,
        "code_verifier": flow.verifier,
    }
    try:
        with httpx2.Client(timeout=WAIT) as client:
            if there.basic:
                names = (quote(settings["client_id"], safe=""), quote(secret, safe=""))
                reply = client.post(there.token, data=form, auth=names)
            else:
                reply = client.post(
                    there.token, data=form | {"client_id": settings["client_id"], "client_secret": secret}
                )
    except httpx2.HTTPError as error:
        raise SsoError(
            "failed", f"LakeDojo can't reach the identity provider ({type(error).__name__})."
        ) from None
    try:
        answer = reply.json()
    except ValueError:
        answer = None
    if (
        reply.status_code != 200
        or not isinstance(answer, dict)
        or not isinstance(answer.get("id_token"), str)
    ):
        said = answer if isinstance(answer, dict) else {}
        why = f"{said.get('error', reply.status_code)}: {said.get('error_description', '')}"[:300]
        raise SsoError(
            "failed", f"The identity provider refused the client ID or the client secret. It said: {why}"
        )
    token = answer["id_token"]
    try:
        key = _key(there, token) or _key(provider(settings["issuer"], fresh=True), token)
        if key is None:
            raise SsoError("failed", "The identity provider signed with a key that it doesn't publish.")
        claims = jwt.decode(
            token,
            key,
            algorithms=ALGORITHMS,
            audience=settings["client_id"],
            issuer=there.issuer,
            leeway=60,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as error:
        raise SsoError("failed", f"What the identity provider sent can't be trusted: {error}") from None
    if claims.get("nonce") != flow.nonce:
        raise SsoError("failed", "What the identity provider sent belongs to another sign-in.")
    return claims


def _key(there: Provider, token: str):
    wanted = jwt.get_unverified_header(token).get("kid")
    try:
        keys = jwt.PyJWKSet.from_dict(there.keys).keys
    except jwt.PyJWTError:
        return None
    for key in keys:
        if key.key_id == wanted and key.public_key_use in (None, "sig"):
            return key
    return keys[0] if wanted is None and len(keys) == 1 else None


def person_of(settings: dict, claims: dict) -> tuple[str, str, str]:
    """The email address, who it is for the identity provider, and the name."""
    claim = settings["claim"] or "email"
    email = claims.get(claim)
    if not isinstance(email, str) or "@" not in email.strip("@") or len(email) > 254 or " " in email.strip():
        raise SsoError(
            "no_email",
            f"The identity provider sent no email address as “{claim}”. "
            f"It sent: {', '.join(sorted(claims))[:300]}.",
        )
    if claim == "email" and claims.get("email_verified") is False:
        raise SsoError("no_email", "The identity provider says that this email address is not verified.")
    name = claims.get("name")
    name = name.strip()[:100] if isinstance(name, str) and name.strip() else email.partition("@")[0][:100]
    return email.strip(), str(claims["sub"])[:500], name


def account_for(db: psycopg.Connection, settings: dict, email: str, subject: str, name: str) -> int:
    """The account of this person. The first time it is found by its email address, later by who the
    person is for the identity provider, so that a new owner of an old address doesn't get the account."""
    found = db.execute(
        "SELECT id, active, sso_subject FROM users WHERE sso_subject = %s", [subject]
    ).fetchone()
    if not found:
        found = db.execute(
            "SELECT id, active, sso_subject FROM users WHERE lower(email) = lower(%s) FOR UPDATE", [email]
        ).fetchone()
        if found and found["sso_subject"]:
            raise SsoError("other_person", f"{email} belongs to someone else at the identity provider now.")
    if found:
        if not found["active"]:
            raise SsoError("off", f"The account of {email} is turned off.")
        if not found["sso_subject"]:
            db.execute("UPDATE users SET sso_subject = %s WHERE id = %s", [subject, found["id"]])
        return found["id"]
    domain = email.rpartition("@")[2].lower()
    if not settings["create_accounts"] or (settings["domains"] and domain not in settings["domains"]):
        raise SsoError("no_account", f"{email} has no account in LakeDojo.")
    made = db.execute(
        "INSERT INTO users (email, name, role, sso_subject) VALUES (%s, %s, 'member', %s) RETURNING id",
        [email, name, subject],
    ).fetchone()["id"]
    if settings["new_workspace"] is not None:
        set_member(db, settings["new_workspace"], made, settings["new_role"])
    return made


@router.get("/callback")
def callback(
    db: Db,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    lakedojo_sso: Annotated[str | None, Cookie()] = None,
):
    """Where the identity provider sends the person back."""
    flow = request.app.state.sso_flows.take(state, lakedojo_sso)
    if not flow:
        return _back("/?sso=expired")
    settings = read_settings(db)
    testing = flow.test_by is not None
    try:
        if error or not code:
            raise SsoError(
                "cancelled" if error == "access_denied" else "failed",
                f"The identity provider did not sign you in. It said: {(error or 'nothing')[:100]}",
            )
        if not testing and not settings["enabled"]:
            raise SsoError("failed", "Single sign-on is off.")
        try:
            secret = request.app.state.vault.unlock(settings["client_secret"])
        except LakeError:
            raise SsoError("failed", "The client secret can't be read any more. Enter it again.") from None
        email, subject, name = person_of(settings, claims_of(settings, secret, flow, code))
        if testing:
            return _tested(db, flow, True, "", email)
        user_id = account_for(db, settings, email, subject, name)
    except psycopg.errors.UniqueViolation:
        return _back("/?sso=failed")
    except SsoError as problem:
        if testing:
            return _tested(db, flow, False, str(problem), None)
        log.warning("Single sign-on refused: %s", problem)
        return _back(f"/?sso={problem.code}")
    response = _back("/")
    start_session(db, response, user_id)
    return response


def _back(path: str) -> RedirectResponse:
    response = RedirectResponse(path, 303)
    response.delete_cookie(FLOW_COOKIE, path="/api/sso")
    return response


def _tested(db: psycopg.Connection, flow: Flow, worked: bool, message: str, email: str | None) -> Response:
    """Turns single sign-on on when the test worked, if the admin who started it still is one."""
    still = db.execute(
        "SELECT id FROM users WHERE id = %s AND role = 'admin' AND active", [flow.test_by]
    ).fetchone()
    if still:
        result = {"ok": worked, "message": message, "email": email, "at": datetime.now(UTC).isoformat()}
        # A test that fails changes nothing for the people who sign in already.
        db.execute("UPDATE sso SET enabled = enabled OR %s, last_test = %s", [worked, Jsonb(result)])
    return _back("/sso")
