from concurrent.futures import ThreadPoolExecutor

import pytest

from lakedojo.security import LoginThrottle, easy_to_guess, may_sign_in, right_password, shared_places

from .helpers import PASSWORD, account, sign_in


def test_first_account_is_admin_and_signed_in(browser):
    client = browser()
    assert client.get("/api/status").json() == {"setup_needed": True}
    assert client.get("/api/me").status_code == 401
    client.post("/api/setup", json=account("ada"))
    assert client.get("/api/me").json()["role"] == "admin"
    assert client.get("/api/status").json() == {"setup_needed": False}


def test_setup_works_only_once_even_at_the_same_moment(browser):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda i: browser_post(browser(), f"user{i}"), range(8)))
    assert sorted(codes) == [201] + [409] * 7


def browser_post(client, name):
    return client.post("/api/setup", json=account(name)).status_code


def test_sign_in_and_out(admin, browser):
    client = browser()
    assert sign_in(client, "ada", "wrong password").status_code == 401
    assert sign_in(client, "nobody").json() == {"detail": "Wrong email or password."}
    reply = sign_in(client, "ADA")
    assert reply.status_code == 200 and "password" not in reply.text
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = client.cookies["lakedojo_session"]
    client.post("/api/logout")
    client.cookies.set("lakedojo_session", token)
    assert client.get("/api/me").status_code == 401


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_only_admins_manage_users(admin, browser, role):
    admin.post("/api/users", json=account("bob", role=role))
    bob = browser()
    assert sign_in(bob, "bob").json()["role"] == role
    bob_id = bob.get("/api/me").json()["id"]
    assert bob.get("/api/users").status_code == 403
    assert bob.post("/api/users", json=account("eve", role="admin")).status_code == 403
    assert bob.patch(f"/api/users/{bob_id}", json={"role": "admin"}).status_code == 403
    assert browser().get("/api/users").status_code == 401


def test_role_change_applies_at_once(admin, browser):
    bob_id = admin.post("/api/users", json=account("bob", role="viewer")).json()["id"]
    bob = browser()
    sign_in(bob, "bob")
    admin.patch(f"/api/users/{bob_id}", json={"role": "admin"})
    assert bob.get("/api/users").status_code == 200


def test_turning_off_a_user_signs_them_out(admin, browser):
    bob_id = admin.post("/api/users", json=account("bob", role="editor")).json()["id"]
    bob = browser()
    sign_in(bob, "bob")
    admin.patch(f"/api/users/{bob_id}", json={"active": False})
    assert bob.get("/api/me").status_code == 401
    assert sign_in(bob, "bob").status_code == 401


def test_last_admin_cannot_be_removed(admin):
    me = admin.get("/api/me").json()["id"]
    assert admin.patch(f"/api/users/{me}", json={"role": "viewer"}).status_code == 409
    assert admin.patch(f"/api/users/{me}", json={"active": False}).status_code == 409
    admin.post("/api/users", json=account("bob", role="admin"))
    assert admin.patch(f"/api/users/{me}", json={"role": "viewer"}).status_code == 200


def test_changing_a_password_signs_out_other_browsers(admin, browser):
    other = browser()
    sign_in(other, "ada")
    wrong = {"current": "not my password", "new": "a brand new password"}
    assert admin.post("/api/me/password", json=wrong).status_code == 400
    admin.post("/api/me/password", json={**wrong, "current": PASSWORD})
    assert admin.get("/api/me").status_code == 200
    assert other.get("/api/me").status_code == 401
    assert sign_in(other, "ada").status_code == 401
    assert sign_in(other, "ada", "a brand new password").status_code == 200


def test_input_is_checked(admin):
    assert admin.post("/api/users", json=account("bob", role="owner")).status_code == 422
    assert (
        admin.post("/api/users", json=account("bob", role="viewer") | {"password": "short"}).status_code
        == 422
    )
    assert admin.post("/api/users", json=account("bob", role="viewer") | {"email": "bob"}).status_code == 422
    assert admin.post("/api/users", json=account("ADA", role="viewer")).status_code == 409
    assert admin.patch("/api/users/999999", json={"name": "x"}).status_code == 404


def test_password_guessing_is_slowed_down(admin, browser):
    client = browser()
    codes = [sign_in(client, "ada", "wrong password").status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert sign_in(client, "ada").status_code == 429
    # Guesses from elsewhere don't lock the person out, until there are many of them.
    throttle = LoginThrottle()
    assert [may_sign_in(throttle, "ada", "there") is not None for _ in range(6)] == [True] * 5 + [False]
    assert may_sign_in(throttle, "ada", "here") is not None
    # Nor does one place get to try account after account, or many places one account.
    assert [may_sign_in(throttle, f"p{n}", "there") is not None for n in range(16)] == [True] * 15 + [False]
    throttle = LoginThrottle()
    assert [may_sign_in(throttle, "ada", f"x{n}") is not None for n in range(21)] == [True] * 20 + [False]


def test_sign_in_limits_dont_lock_everybody_out(admin, browser, tmp_path):
    """Behind Docker all visitors come from one address. That may not turn the limits against them."""
    throttle = LoginThrottle()
    # Right passwords don't count, however many people sign in from one place.
    for number in range(60):
        right_password(throttle, may_sign_in(throttle, f"p{number % 3}", "office"))
    # A place that everyone shares has no limit of its own: wrong guesses at others leave Ada alone.
    shared = {"172.18.0.1"}
    for number in range(50):
        may_sign_in(throttle, f"guess{number}", "172.18.0.1", shared)
    assert may_sign_in(throttle, "ada", "172.18.0.1", shared) is not None
    # One's own wrong tries still count there, and guesses that were refused don't add up elsewhere.
    tries = [may_sign_in(throttle, "bob", "172.18.0.1", shared) is not None for _ in range(30)]
    assert tries == [True] * 5 + [False] * 25
    assert may_sign_in(throttle, "bob", "other") is not None
    # A right password among wrong ones doesn't wipe the count of the place.
    throttle = LoginThrottle()
    for number in range(19):
        may_sign_in(throttle, f"guess{number}", "cafe")
        right_password(throttle, may_sign_in(throttle, "own", "cafe"))
    assert may_sign_in(throttle, "guess19", "cafe") is not None
    assert may_sign_in(throttle, "guess20", "cafe") is None

    (routes := tmp_path / "route").write_text(
        "Iface\tDestination\tGateway\tFlags\neth0\t00000000\t010012AC\t0003\neth0\t000012AC\t00000000\t0001\n"
    )
    assert shared_places(str(routes)) == {"", "127.0.0.1", "::1", "172.18.0.1"}
    # In the product: many people who sign in one after the other are not refused.
    client = browser()
    for _ in range(25):
        assert sign_in(client, "ada").status_code == 200


@pytest.mark.parametrize("password", ["1234567890", "Password123!", "aaaaaaaaaaaa", "qwertyuiop"])
def test_easy_passwords_are_refused(admin, password):
    reply = admin.post("/api/users", json=account("bob", role="viewer") | {"password": password})
    assert reply.status_code == 422, reply.text
    assert admin.post("/api/me/password", json={"current": PASSWORD, "new": password}).status_code == 422
    me = admin.get("/api/me").json()["id"]
    assert admin.patch(f"/api/users/{me}", json={"password": password}).status_code == 422


def test_what_counts_as_easy():
    assert easy_to_guess("marianne-12", "marianne", "marianne@example.com", "Marianne")
    assert easy_to_guess("marianne@example.com", "marianne", "marianne@example.com")
    assert not easy_to_guess("correct horse battery", "marianne")
    assert not easy_to_guess("Tr0mbone-lamp-41", "marianne")
    assert not easy_to_guess("marianne likes trombones", "marianne")


def test_other_sites_cannot_send_requests(admin):
    reply = admin.post("/api/logout", headers={"Origin": "https://evil.example"})
    assert reply.status_code == 403
    assert admin.post("/api/logout", headers={"Origin": "http://testserver"}).status_code == 204
