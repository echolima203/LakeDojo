"""Pull requests. Git itself doesn't know them, so each host has its own way.

LakeDojo opens them on GitHub. For GitLab and Bitbucket it gives a link to the page that does it.
"""

from urllib.parse import quote, urlsplit

import httpx2

from .lake import LakeError

GITHUB = "https://api.github.com"
SECONDS = 20
RIGHTS = (
    "GitHub doesn't let this token do that. It needs the right “Pull requests: read and write” "
    "for this repository."
)


class HostError(LakeError):
    pass


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return {"github.com": "github", "gitlab.com": "gitlab", "bitbucket.org": "bitbucket"}.get(host, "")


def page_for(url: str, branch: str) -> str | None:
    """Where a person can open a pull request for this branch."""
    url, branch = url.removesuffix(".git"), quote(branch, safe="")
    return {
        "github": f"{url}/pull/new/{branch}",
        "gitlab": f"{url}/-/merge_requests/new?merge_request%5Bsource_branch%5D={branch}",
        "bitbucket": f"{url}/pull-requests/new?source={branch}",
    }.get(host_of(url))


class GitHub:
    def __init__(self, url: str, token: str) -> None:
        owner, name, *_ = [*urlsplit(url).path.strip("/").split("/"), "", ""]
        self.owner, self.path = owner, f"/repos/{quote(owner)}/{quote(name.removesuffix('.git'))}"
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "LakeDojo",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _ask(self, method: str, path: str = "", **more):
        try:
            reply = httpx2.request(
                method, GITHUB + self.path + path, headers=self.headers, timeout=SECONDS, **more
            )
            answer = reply.json()
        except (httpx2.HTTPError, ValueError):
            raise HostError("GitHub can't be reached at the moment. Try again later.") from None
        if reply.is_success:
            return answer
        if reply.status_code == 401:
            raise HostError("GitHub refused this token. It may have expired.")
        if reply.status_code in (403, 404):
            raise HostError(RIGHTS)
        said = [str(answer.get("message", ""))] if isinstance(answer, dict) else []
        for problem in (answer.get("errors") or []) if said else []:
            said.append(str(problem.get("message", "")) if isinstance(problem, dict) else str(problem))
        raise HostError(
            f"GitHub answered: {' '.join(part for part in said if part)[:500] or reply.status_code}"
        )

    def main_branch(self) -> str:
        return self._ask("GET")["default_branch"]

    def newest(self, branch: str) -> dict | None:
        """The last pull request of this branch, also when it is closed."""
        about = {"head": f"{self.owner}:{branch}", "state": "all", "per_page": 1}
        found = self._ask("GET", "/pulls", params=about)
        return self._shown(found[0]) if found else None

    def open(self, branch: str, into: str, title: str, text: str) -> dict:
        new = {"title": title, "body": text, "head": branch, "base": into}
        return self._shown(self._ask("POST", "/pulls", json=new))

    @staticmethod
    def _shown(found: dict) -> dict:
        state = "merged" if found.get("merged_at") else found["state"]
        # Only an address of GitHub becomes a link.
        url = found["html_url"] if str(found["html_url"]).startswith("https://github.com/") else None
        return {"number": found["number"], "title": found["title"], "url": url, "state": state}
