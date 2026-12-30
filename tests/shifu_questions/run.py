"""Ask Shifu 20 fixed questions and check the answers.

The same test as "Quality" on the Shifu page, for the command line:
    python3 tests/shifu_questions/run.py http://localhost:8080 admin@example.com

It asks for the password, or reads it from LAKEDOJO_PASSWORD. The questions go to the model that is set
up for Shifu. They are in server/lakedojo/shifu_questions.py.
"""

import getpass
import json
import os
import sys
import time
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener


class LakeDojo:
    def __init__(self, address: str, email: str, password: str) -> None:
        self.address = address.rstrip("/")
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self.call("/login", {"email": email, "password": password})

    def call(self, path: str, body=None, method: str | None = None) -> str:
        data = body if isinstance(body, bytes | None) else json.dumps(body).encode()
        request = Request(f"{self.address}/api{path}", data, method=method)
        request.add_header("Content-Type", "application/json")
        try:
            return self.opener.open(request, timeout=600).read().decode()
        except HTTPError as error:
            raise SystemExit(f"{path}: {error.read().decode()}") from None


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    password = os.environ.get("LAKEDOJO_PASSWORD") or getpass.getpass("Password: ")
    lakedojo = LakeDojo(sys.argv[1], sys.argv[2], password)
    made = json.loads(lakedojo.call("/shifu/tests", {}))["id"]
    shown = None
    while True:
        test = next(test for test in json.loads(lakedojo.call("/shifu/tests")) if test["id"] == made)
        if shown is None:
            print(f"{test['model']}, values {'shared' if test['share_values'] else 'hidden'}\n")
            shown = 0
        for number, one in enumerate(test["results"][shown:], shown + 1):
            print(
                f"{'ok    ' if one['right'] else 'FAILED'} {number}. {one['question']} ({one['seconds']} s)"
            )
            if not one["right"]:
                said = "\n".join(filter(None, [one["code"], one["answer"], one["problem"]]))
                print("\n".join(f"       | {line}" for line in said.strip().splitlines()))
        shown = len(test["results"])
        if test["status"] != "running":
            break
        time.sleep(2)
    print(f"\n{test['good']} of {test['questions']} right. {test['error'] or ''}")
    sys.exit(0 if test["good"] == test["questions"] and not test["error"] else 1)


if __name__ == "__main__":
    main()
