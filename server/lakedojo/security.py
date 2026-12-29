"""Passwords, session tokens and slowing down password guessing."""

import hashlib
import ipaddress
import re
import secrets
import threading
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from fastapi.responses import JSONResponse

_hasher = PasswordHasher()
# Each check takes 64 MB, and anyone can ask for one, so only a few at the same time.
_places = threading.Semaphore(4)
# Checked when the account does not exist, so both cases take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_hex())


def hash_password(password: str) -> str:
    with _places:
        return _hasher.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    try:
        with _places:
            return _hasher.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerificationError, InvalidHashError):
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class LoginThrottle:
    """After a few wrong passwords for one account, make it wait."""

    def __init__(self, limit: int = 5, window: float = 60, clock=time.monotonic):
        self._limit, self._window, self._clock = limit, window, clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def try_start(self, key: str, limit: int | None = None) -> bool:
        """Count an attempt. False means there were too many already."""
        now = self._clock()
        with self._lock:
            for other in list(self._failures):
                recent = [t for t in self._failures[other] if now - t < self._window]
                if recent:
                    self._failures[other] = recent
                else:
                    del self._failures[other]
            attempts = self._failures.setdefault(key, [])
            if len(attempts) >= (limit or self._limit):
                return False
            attempts.append(now)
            return True

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def take_back(self, key: str) -> None:
        """The last attempt was no wrong guess, so it doesn't count. Earlier ones still do."""
        with self._lock:
            if attempts := self._failures.get(key):
                attempts.pop()


# Many guesses at many accounts from one place, or at one account from many places.
MANY = 20


def shared_places(routes: str = "/proc/net/route") -> set[str]:
    """Addresses that many visitors come from at once, so that they say nothing about who it is: this
    machine itself, and the gateway through which Docker passes on everyone who comes from outside."""
    found = {"", "127.0.0.1", "::1"}
    try:
        for line in open(routes).read().splitlines()[1:]:
            parts = line.split()
            if len(parts) > 2 and parts[1] == "00000000":
                found.add(str(ipaddress.ip_address(bytes.fromhex(parts[2])[::-1])))
    except (OSError, ValueError):
        pass
    return found


SHARED = shared_places()


def may_sign_in(
    throttle: LoginThrottle, email: str, place: str, shared: set[str] = SHARED
) -> list[str] | None:
    """Counts a try to sign in. None: too many. Else what to pass to right_password when the password
    was right, because only wrong guesses count.

    Someone else's wrong guesses from another place don't lock a person out, until there are many. A place
    that everyone shares gets no limit of its own, or a few wrong guesses there would lock everybody out."""
    own, account, origin = f"{email}|{place}", f"account|{email}", f"from|{place}"
    counted = [(own, None), (account, MANY)] + ([] if place in shared else [(origin, MANY)])
    allowed = [throttle.try_start(key, limit) for key, limit in counted]
    if all(allowed):
        return [key for key, _ in counted]
    for (key, _), was in zip(counted[1:], allowed[1:], strict=True):
        # A try that was refused anyway doesn't add to the limits of others.
        if was and not allowed[0]:
            throttle.take_back(key)
    return None


def right_password(throttle: LoginThrottle, keys: list[str]) -> None:
    """The password was right: forget this person's own wrong tries, and don't count this one elsewhere."""
    throttle.succeeded(keys[0])
    for key in keys[1:]:
        throttle.take_back(key)


COMMON = {
    "password", "passwordpassword", "qwertyuiop", "qwerty", "qwertyqwerty", "abcdefghij", "administrator",
    "changeme", "letmein", "welcome", "iloveyou", "lakedojo", "q w e r t y u i o p".replace(" ", ""),
    "1q2w3e4r5t", "1q2w3e4r5t6y", "1qaz2wsx3edc", "zaq12wsxcde3", "asdfghjkl", "asdfghjklö", "zxcvbnm",
    "mypassword", "secretpassword", "adminadmin", "adminpassword", "passw0rd", "p@ssw0rd", "p@ssword",
    "trustno", "sunshine", "princess", "football", "baseball", "superman", "dragon", "monkey", "master",
}  # fmt: skip
EASY = "This password is too easy to guess. A few unrelated words work well."


def easy_to_guess(password: str, *theirs: str) -> bool:
    """Length alone lets through what every list of guesses starts with."""
    low = password.lower()
    core = low.strip("0123456789!?.,;:-_#*@$%&+= ")
    if len(set(low)) < 5 or not core or core in COMMON:
        return True
    for word in theirs:
        word = word.lower().strip()
        if len(word) >= 4 and word in low and len(low.replace(word, "")) < 6:
            return True
    return False


class BodyLimit:
    """Refuses a request that is far larger than anything the pages send, before it fills the memory.

    Files go to disk as they arrive, and those addresses count for themselves."""

    def __init__(self, app, files: re.Pattern, limit: int = 30 * 2**20) -> None:
        self.app, self.files, self.limit = app, files, limit

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or self.files.fullmatch(scope["path"]):
            return await self.app(scope, receive, send)
        said = dict(scope["headers"]).get(b"content-length", b"0")
        if not said.isdigit() or int(said) > self.limit:
            return await JSONResponse({"detail": "This is too large."}, 413)(scope, receive, send)
        size = 0

        async def count():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > self.limit:
                raise HTTPException(413, "This is too large.")
            return message

        await self.app(scope, count, send)
