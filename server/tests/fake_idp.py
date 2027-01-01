import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa


class FakeIdp:
    """Stands in for a company's identity provider that speaks OpenID Connect. Tests say who signs in."""

    def __init__(self, client="lakedojo", secret="idp secret: ~/+&"):
        self.client, self.secret = client, secret
        self.key, self.kid = rsa.generate_private_key(65537, 2048), "key-1"
        self.post_only = False
        """Takes the client secret only in the form, as some do."""
        self.codes, self.forms = {}, []
        self.change = lambda claims: claims
        """For a test that wants a token that is wrong in some way."""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    return self.reply(200, outer.about())
                if self.path == "/keys":
                    return self.reply(200, outer.keys())
                self.reply(404, {"error": "not_found"})

            def do_POST(self):
                form = parse_qs(self.rfile.read(int(self.headers["content-length"])).decode())
                form = {name: values[0] for name, values in form.items()}
                outer.forms.append(form)
                given = (form.get("client_id"), form.get("client_secret"))
                if (said := self.headers.get("authorization", "")).startswith(
                    "Basic "
                ) and not outer.post_only:
                    given = tuple(unquote(part) for part in base64.b64decode(said[6:]).decode().split(":", 1))
                if self.path != "/token" or given != (outer.client, outer.secret):
                    return self.reply(401, {"error": "invalid_client", "error_description": "wrong secret"})
                asked = outer.codes.pop(form.get("code"), None)
                challenge = base64.urlsafe_b64encode(
                    hashlib.sha256(form.get("code_verifier", "").encode()).digest()
                ).rstrip(b"=")
                if (
                    not asked
                    or asked["challenge"] != challenge.decode()
                    or asked["redirect"] != form["redirect_uri"]
                ):
                    return self.reply(400, {"error": "invalid_grant"})
                self.reply(200, {"token_type": "Bearer", "access_token": "x", "id_token": outer.token(asked)})

            def reply(self, status, content):
                body = json.dumps(content).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def about(self):
        return {
            "issuer": self.address,
            "authorization_endpoint": f"{self.address}/authorize",
            "token_endpoint": f"{self.address}/token",
            "jwks_uri": f"{self.address}/keys",
            "token_endpoint_auth_methods_supported": ["client_secret_post"]
            if self.post_only
            else ["client_secret_basic", "client_secret_post"],
        }

    def keys(self):
        key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [key | {"kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def sign_in(self, question: dict, **claims) -> str:
        """The person signed in at the identity provider's page. Gives the code that goes back."""
        code = f"code-{len(self.codes)}-{time.monotonic_ns()}"
        self.codes[code] = {
            "claims": claims,
            "nonce": question["nonce"],
            "challenge": question["code_challenge"],
            "redirect": question["redirect_uri"],
        }
        return code

    def token(self, asked: dict, key=None) -> str:
        now = int(time.time())
        claims = {
            "iss": self.address,
            "aud": self.client,
            "iat": now,
            "exp": now + 300,
            "nonce": asked["nonce"],
        }
        claims = self.change(claims | asked["claims"])
        return jwt.encode(claims, key or self.key, "RS256", headers={"kid": self.kid})

    def close(self):
        self.server.shutdown()
        self.server.server_close()
