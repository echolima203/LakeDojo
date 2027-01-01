from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from lakedojo import sso
from lakedojo.main import app

from .fake_idp import FakeIdp
from .helpers import account, sign_in


@pytest.fixture
def idp():
    sso._providers.clear()
    fake = FakeIdp()
    yield fake
    fake.close()


def settings(idp, **more):
    return {"issuer": idp.address, "client_id": idp.client, "client_secret": idp.secret, **more}


def question_of(reply) -> dict:
    """What LakeDojo asks the identity provider, from the address where it sends the browser."""
    address = reply.json()["address"] if reply.headers.get("content-type") == "application/json" else None
    address = address or reply.headers["location"]
    return {name: values[0] for name, values in parse_qs(urlsplit(address).query).items()}


def turn_on(admin, idp, email="ada@example.com", **more):
    """As the admin does it: save, then a test sign-in at the identity provider."""
    assert admin.put("/api/sso", json=settings(idp, **more)).status_code == 200
    question = question_of(admin.post("/api/sso/test"))
    code = idp.sign_in(question, sub="ada-1", email=email)
    back = admin.get(
        "/api/sso/callback", params={"code": code, "state": question["state"]}, follow_redirects=False
    )
    assert back.headers["location"] == "/sso"
    return admin.get("/api/sso").json()


def come_back(client, idp, **claims):
    """Someone presses the button, signs in at the identity provider and comes back."""
    start = client.get("/api/sso/start", follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"].startswith(idp.address + "/authorize?")
    question = question_of(start)
    code = idp.sign_in(question, **claims)
    return client.get(
        "/api/sso/callback", params={"code": code, "state": question["state"]}, follow_redirects=False
    )


def test_it_is_off_until_a_test_sign_in_worked(admin, browser, idp):
    assert browser().get("/api/sso/sign-in").json() == {"on": False}
    saved = admin.put("/api/sso", json=settings(idp, label="Example Corp")).json()
    assert not saved["enabled"] and saved["has_secret"] and "client_secret" not in saved
    assert browser().get("/api/sso/start", follow_redirects=False).headers["location"] == "/?sso=failed"
    question = question_of(admin.post("/api/sso/test"))
    assert question["redirect_uri"] == "http://testserver/api/sso/callback"
    assert question["scope"] == "openid email profile" and question["code_challenge_method"] == "S256"
    now = turn_on(admin, idp, label="Example Corp")
    assert now["enabled"] and now["last_test"]["ok"] and now["last_test"]["email"] == "ada@example.com"
    assert browser().get("/api/sso/sign-in").json() == {
        "on": True,
        "label": "Example Corp",
        "passwords": "all",
    }


def test_the_secret_is_stored_locked_and_never_shown(admin, idp):
    admin.put("/api/sso", json=settings(idp))
    with app.state.pool.connection() as db:
        stored = bytes(db.execute("SELECT client_secret FROM sso").fetchone()["client_secret"])
    assert idp.secret.encode() not in stored and app.state.vault.unlock(stored) == idp.secret
    assert idp.secret not in admin.get("/api/sso").text


def test_a_wrong_secret_fails_the_test_and_says_why(admin, idp):
    admin.put("/api/sso", json=settings(idp) | {"client_secret": "another one"})
    question = question_of(admin.post("/api/sso/test"))
    code = idp.sign_in(question, sub="ada-1", email="ada@example.com")
    admin.get("/api/sso/callback", params={"code": code, "state": question["state"]}, follow_redirects=False)
    now = admin.get("/api/sso").json()
    assert not now["enabled"] and not now["last_test"]["ok"]
    assert "invalid_client" in now["last_test"]["message"]


def test_a_failed_test_leaves_it_on_but_another_provider_turns_it_off(admin, idp):
    turn_on(admin, idp)
    question = question_of(admin.post("/api/sso/test"))
    admin.get("/api/sso/callback", params={"error": "access_denied", "state": question["state"]})
    now = admin.get("/api/sso").json()
    assert now["enabled"] and not now["last_test"]["ok"]
    # Keeping the secret and changing what is only LakeDojo's keeps it on.
    kept = settings(idp, passwords="admins") | {"client_secret": None}
    assert admin.put("/api/sso", json=kept).json()["enabled"]
    assert not admin.put("/api/sso", json=kept | {"client_id": "other"}).json()["enabled"]


def test_only_admins_see_and_change_it(admin, person, browser, idp):
    bob = person("bob", "editor")
    assert bob.get("/api/sso").status_code == 403
    assert bob.put("/api/sso", json=settings(idp)).status_code == 403
    assert bob.post("/api/sso/test").status_code == 403
    assert bob.post("/api/sso/off").status_code == 403
    assert browser().get("/api/sso").status_code == 401


def test_an_address_without_https_is_refused(admin, idp, monkeypatch):
    monkeypatch.delenv("LAKEDOJO_SSO_ALLOW_HTTP")
    reply = admin.put("/api/sso", json=settings(idp))
    assert reply.status_code == 422 and "https://" in reply.json()["detail"]


def test_someone_with_an_account_signs_in(admin, person, browser, idp):
    person("bob", "editor")
    turn_on(admin, idp)
    client = browser()
    back = come_back(client, idp, sub="bob-1", email="Bob@Example.com", name="Bob")
    assert back.status_code == 303 and back.headers["location"] == "/"
    cookie = back.headers["set-cookie"].lower()
    assert "lakedojo_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    me = client.get("/api/me").json()
    assert me["email"] == "bob@example.com" and me["role"] == "editor" and me["last_login_at"]
    # The secret went in the header, written so that its odd characters arrive.
    assert "client_secret" not in idp.forms[-1]


def test_a_provider_that_wants_the_secret_in_the_form(admin, person, browser, idp):
    idp.post_only = True
    person("bob", "viewer")
    turn_on(admin, idp)
    client = browser()
    assert come_back(client, idp, sub="bob-1", email="bob@example.com").headers["location"] == "/"
    assert idp.forms[-1]["client_secret"] == idp.secret and client.get("/api/me").status_code == 200


def test_without_an_account_nobody_gets_in(admin, browser, idp):
    turn_on(admin, idp)
    client = browser()
    assert (
        come_back(client, idp, sub="eve-1", email="eve@example.com").headers["location"] == "/?sso=no_account"
    )
    assert client.get("/api/me").status_code == 401


def test_new_people_get_an_account_when_the_admin_wants_that(admin, browser, idp):
    main = admin.get("/api/me").json()["workspace"]
    turn_on(admin, idp, create_accounts=True, domains=["Example.com"], new_workspace=main, new_role="editor")
    carol = browser()
    assert (
        come_back(carol, idp, sub="carol-1", email="carol@example.com", name="Carol C").headers["location"]
        == "/"
    )
    me = carol.get("/api/me").json()
    assert (me["name"], me["role"], me["admin"], me["workspace"]) == ("Carol C", "editor", False, main)
    # Another company's address gets nothing.
    mallory = browser()
    assert (
        come_back(mallory, idp, sub="m-1", email="mallory@evil.example").headers["location"]
        == "/?sso=no_account"
    )
    # She has no password, so nobody signs in as her with one, and she can't be asked for the old one.
    assert carol.post("/api/login", json={"email": "carol@example.com", "password": ""}).status_code == 401
    change = carol.post("/api/me/password", json={"current": "", "new": "correct horse battery"})
    assert change.status_code == 400 and "company" in change.json()["detail"]


def test_new_people_without_a_workspace_wait_for_an_admin(admin, browser, idp):
    turn_on(admin, idp, create_accounts=True)
    dan = browser()
    come_back(dan, idp, sub="dan-1", email="dan@example.com")
    assert dan.get("/api/me").json()["workspace"] is None
    assert dan.get("/api/schemas").status_code == 403


def test_an_account_that_is_turned_off_stays_out(admin, person, browser, idp):
    bob = person("bob", "viewer")
    turn_on(admin, idp)
    admin.patch(f"/api/users/{bob.user_id}", json={"active": False})
    assert come_back(browser(), idp, sub="bob-1", email="bob@example.com").headers["location"] == "/?sso=off"


def test_the_account_follows_the_person_and_not_the_address(admin, person, browser, idp):
    person("bob", "viewer")
    turn_on(admin, idp)
    assert come_back(browser(), idp, sub="bob-1", email="bob@example.com").headers["location"] == "/"
    # Bob left, and the company gave his address to someone new.
    other = come_back(browser(), idp, sub="bob-2", email="bob@example.com")
    assert other.headers["location"] == "/?sso=other_person"
    # Bob got another address at the company. He is still Bob.
    bob = browser()
    assert come_back(bob, idp, sub="bob-1", email="robert@example.com").headers["location"] == "/"
    assert bob.get("/api/me").json()["email"] == "bob@example.com"


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"sub": "b", "name": "Bob"}, "no_email"),
        ({"sub": "b", "email": "bob@example.com", "email_verified": False}, "no_email"),
        ({"sub": "b", "email": ["bob@example.com"]}, "no_email"),
    ],
)
def test_no_trusted_email_address_no_sign_in(admin, person, browser, idp, claims, code):
    person("bob", "viewer")
    turn_on(admin, idp)
    assert come_back(browser(), idp, **claims).headers["location"] == f"/?sso={code}"


def test_another_claim_can_hold_the_address(admin, person, browser, idp):
    person("bob", "viewer")
    # The test sign-in says which claims came, when the chosen one is missing.
    failed = turn_on(admin, idp, claim="upn")
    assert not failed["enabled"] and "“upn”" in failed["last_test"]["message"]
    assert "email, exp" in failed["last_test"]["message"]
    admin.put("/api/sso", json=settings(idp, claim="preferred_username"))
    question = question_of(admin.post("/api/sso/test"))
    code = idp.sign_in(question, sub="ada-1", preferred_username="ada@example.com")
    admin.get("/api/sso/callback", params={"code": code, "state": question["state"]})
    assert admin.get("/api/sso").json()["enabled"]
    client = browser()
    assert come_back(client, idp, sub="b", preferred_username="bob@example.com").headers["location"] == "/"


@pytest.mark.parametrize(
    "change",
    [
        lambda claims: claims | {"aud": "another-app"},
        lambda claims: claims | {"iss": "https://evil.example"},
        lambda claims: claims | {"exp": claims["iat"] - 3600},
        lambda claims: claims | {"nonce": "of another sign-in"},
        lambda claims: {key: value for key, value in claims.items() if key != "exp"},
    ],
)
def test_a_token_that_is_not_for_this_sign_in_is_refused(admin, person, browser, idp, change):
    person("bob", "viewer")
    turn_on(admin, idp)
    idp.change = change
    client = browser()
    assert come_back(client, idp, sub="b", email="bob@example.com").headers["location"] == "/?sso=failed"
    assert client.get("/api/me").status_code == 401


def test_a_token_signed_by_someone_else_is_refused(admin, person, browser, idp):
    person("bob", "viewer")
    turn_on(admin, idp)
    forger = rsa.generate_private_key(65537, 2048)
    honest = idp.token
    idp.token = lambda asked: honest(asked, key=forger)
    assert come_back(browser(), idp, sub="b", email="bob@example.com").headers["location"] == "/?sso=failed"


def test_new_keys_at_the_provider_are_found(admin, person, browser, idp):
    person("bob", "viewer")
    turn_on(admin, idp)
    idp.key, idp.kid = rsa.generate_private_key(65537, 2048), "key-2"
    assert come_back(browser(), idp, sub="b", email="bob@example.com").headers["location"] == "/"


def test_the_way_back_works_once_and_only_in_the_same_browser(admin, person, browser, idp):
    person("bob", "viewer")
    turn_on(admin, idp)
    bob, thief = browser(), browser()
    question = question_of(bob.get("/api/sso/start", follow_redirects=False))
    code = idp.sign_in(question, sub="b", email="bob@example.com")
    back = {"code": code, "state": question["state"]}
    stolen = thief.get("/api/sso/callback", params=back, follow_redirects=False)
    assert stolen.headers["location"] == "/?sso=expired" and thief.get("/api/me").status_code == 401
    assert bob.get("/api/sso/callback", params=back, follow_redirects=False).headers["location"] == "/"
    again = browser()
    again.cookies.set("lakedojo_sso", bob.cookies.get("lakedojo_sso") or "x")
    assert (
        again.get("/api/sso/callback", params=back, follow_redirects=False).headers["location"]
        == "/?sso=expired"
    )
    nothing = browser().get("/api/sso/callback", follow_redirects=False)
    assert nothing.headers["location"] == "/?sso=expired"


def test_cancelling_at_the_provider(admin, browser, idp):
    turn_on(admin, idp)
    client = browser()
    question = question_of(client.get("/api/sso/start", follow_redirects=False))
    back = client.get(
        "/api/sso/callback",
        params={"error": "access_denied", "state": question["state"]},
        follow_redirects=False,
    )
    assert back.headers["location"] == "/?sso=cancelled"


def test_passwords_only_for_admins(admin, person, browser, idp):
    person("bob", "editor")
    turn_on(admin, idp, passwords="admins")
    refused = sign_in(browser(), "bob")
    assert refused.status_code == 403 and "single sign-on" in refused.json()["detail"]
    # A wrong password says nothing about that.
    assert sign_in(browser(), "bob", "wrong password").status_code == 401
    assert sign_in(browser(), "ada").status_code == 200
    assert come_back(browser(), idp, sub="b", email="bob@example.com").headers["location"] == "/"
    # When it is turned off, passwords work again for everyone.
    assert not admin.post("/api/sso/off").json()["enabled"]
    assert sign_in(browser(), "bob").status_code == 200


def test_adding_someone_without_a_password(admin, browser, idp):
    new = account("gina", role="viewer") | {"password": None}
    assert admin.post("/api/users", json=new).status_code == 422
    turn_on(admin, idp)
    assert admin.post("/api/users", json=new).status_code == 201
    assert sign_in(browser(), "gina", "").status_code == 401
    gina = browser()
    assert come_back(gina, idp, sub="g", email="gina@example.com").headers["location"] == "/"
    assert gina.get("/api/me").json()["role"] == "viewer"


def test_another_identity_provider_starts_from_the_addresses_again(admin, person, browser, idp):
    person("bob", "viewer")
    turn_on(admin, idp)
    come_back(browser(), idp, sub="same-number", email="bob@example.com")
    other = FakeIdp()
    try:
        turn_on(admin, other)
        assert come_back(browser(), other, sub="b-9", email="bob@example.com").headers["location"] == "/"
    finally:
        other.close()


def test_an_address_that_is_no_identity_provider(admin, idp):
    admin.put("/api/sso", json=settings(idp) | {"issuer": idp.address + "/nothing"})
    reply = admin.post("/api/sso/test")
    assert reply.status_code == 400 and "404" in reply.json()["detail"]
    admin.put("/api/sso", json=settings(idp) | {"issuer": "http://127.0.0.1:9"})
    reply = admin.post("/api/sso/test")
    assert reply.status_code == 400 and "can't reach" in reply.json()["detail"]
