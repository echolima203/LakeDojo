"""Signs in to Google as a service account, with the JSON file that Google gave for it."""

import base64
import json
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

TOKEN = "https://oauth2.googleapis.com/token"


def sign_in_form(password: str, username: str, scope: str) -> dict:
    """What to send to TOKEN. Raises a ValueError when the key can't be right."""
    try:
        key = json.loads(password)
        account, private = key["client_email"], key["private_key"]
        signer = serialization.load_pem_private_key(private.encode(), None)
    except (ValueError, LookupError, TypeError, AttributeError):
        raise ValueError("Enter the whole JSON file that Google gave for the service account.") from None
    if account != username:
        raise ValueError(f"This key is of another service account: {account}.")
    now = int(time.time())
    claims = {"iss": account, "scope": scope, "aud": TOKEN, "iat": now, "exp": now + 3600}
    signed = b".".join(_url_safe(json.dumps(part).encode()) for part in ({"alg": "RS256"}, claims))
    signature = _url_safe(signer.sign(signed, padding.PKCS1v15(), hashes.SHA256()))
    return {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": (signed + b"." + signature).decode(),
    }


def _url_safe(content: bytes) -> bytes:
    return base64.urlsafe_b64encode(content).rstrip(b"=")
