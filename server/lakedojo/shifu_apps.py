"""What Shifu sees of the app that is open beside the chat, and how it proposes to change or make one."""

import ast
import re
import uuid
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .app_content import MAX_FILES, AppContent, AppFile, FileName
from .web_access import may_use

MAX_SEEN = 150_000
"""Characters of all the files together."""

ABSOLUTE = re.compile(r"""\b(?:fetch|EventSource|XMLHttpRequest\(\)\.open)\(\s*["'`]/(?!/)""")
ELSEWHERE = re.compile(
    r"""<(?:script|link|img)\b[^>]*\b(?:src|href)\s*=\s*["']?(https?:)?//([^/"'\s>?#]*)""", re.IGNORECASE
)


class AskedApp(BaseModel):
    """The app beside the chat, as it is on the page."""

    files: Annotated[list[AppFile], Field(max_length=MAX_FILES)]
    open: FileName | None = None
    internet: bool = False
    error: Annotated[str, StringConstraints(max_length=5_000)] = ""

    def seen(self) -> set[str]:
        """The files that fit. The one that is open comes first."""
        names, room = set(), MAX_SEEN
        for file in sorted(self.files, key=lambda file: (file.name != self.open, len(file.text))):
            room -= len(file.text)
            if room < 0:
                break
            names.add(file.name)
        return names


def describe_app(app: AskedApp) -> list[str]:
    seen = app.seen()
    parts = ["<app>"]
    for file in app.files:
        text = file.text if file.name in seen else "(Left out, because the app is very long.)"
        parts += [f'<file name="{file.name}">', text, "</file>"]
    if app.error:
        parts += ["<error>", app.error, "</error>"]
    parts.append(f"Its switch “Internet access” is {'on' if app.internet else 'off'}.")
    if app.open:
        parts.append(f"The person looks at {app.open}.")
    return [*parts, "</app>"]


def propose_app(app: AskedApp | None, given: dict, web: dict) -> tuple[dict | None, str]:
    """The proposal for the chat, and what Shifu hears about it. "web" is what an admin allows apps."""
    now = {file.name: file.text for file in app.files} if app else {}
    try:
        files = [AppFile(**file) for file in given["files"]]
        made = {file.name: file.text for file in files}
        content = AppContent(files=[AppFile(name=name, text=text) for name, text in (now | made).items()])
    except ValidationError:
        return None, "These are not valid files. Names have letters, digits, _, - and . without folders."
    if app and (unseen := [name for name in made if name in now and name not in app.seen()]):
        return None, f"You have not seen {', '.join(unseen)}, so you can't change it."
    changed = {name: text for name, text in made.items() if now.get(name) != text}
    if not changed:
        return None, "The app is already exactly like this, so this changes nothing. Don't propose it again."
    if not content.can_start:
        return None, "An app needs a file app.py, or a page index.html."
    for name, text in changed.items():
        if problem := find_problem(name, text, web):
            return None, f"{name}: {problem} Nothing was proposed. Give all the files again."
    proposal = {
        "type": "app",
        "id": uuid.uuid4().hex,
        "name": "" if app else " ".join(given["name"].split())[:200] or "New app",
        "files": [{"name": name, "text": text} for name, text in changed.items()],
    }
    if app:
        return proposal, "The person sees the changes in the chat and decides whether to use them."
    return proposal, (
        "The person sees the files in the chat, with a button that makes the app. Then they deploy it."
    )


def find_problem(name: str, text: str, web: dict) -> str | None:
    if name.endswith(".py"):
        try:
            ast.parse(text)
        except (SyntaxError, ValueError) as problem:
            return f"this is not valid Python: {problem}."
    if name.endswith((".html", ".js")):
        if ABSOLUTE.search(text):
            return 'an address can\'t start with /, or it does not reach the app. Use "notes", not "/notes".'
        for scheme, site in ELSEWHERE.findall(text):
            if scheme.lower() == "http:":
                return f"a page can only load things with https, and not from http://{site}."
            if not may_use(web, site.lower()):
                return (
                    f"a page can't load anything from the internet that an admin has not allowed for apps, "
                    f"and {site} is not allowed. Write it yourself or do without it."
                )
    return None
