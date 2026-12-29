"""Encrypts the passwords of other databases, so a copy of LakeDojo's database doesn't give them away."""

import base64
import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .lake import LakeError


class Vault:
    def __init__(self, secret: str | None = None) -> None:
        """With its own key, or with the one that a backup was made with."""
        secret = secret or Path(os.environ["LAKEDOJO_VAULT_KEY_FILE"]).read_text().strip()
        if len(secret) < 32:
            raise ValueError("The key in LAKEDOJO_VAULT_KEY_FILE is too short.")
        self.secret = secret
        self._fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))

    def lock(self, secret: str) -> bytes:
        return self._fernet.encrypt(secret.encode())

    def unlock(self, locked: bytes) -> str:
        try:
            return self._fernet.decrypt(bytes(locked)).decode()
        except InvalidToken:
            # For example after restoring the database without the "secrets" volume.
            raise LakeError("The password can't be read any more. An admin must enter it again.") from None
