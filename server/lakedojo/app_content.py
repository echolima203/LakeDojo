"""The files of an app, as they are saved."""

import json
import re
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

MAX_FILES = 50
FileName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")]
IMPORTS_STREAMLIT = re.compile(r"^\s*(import|from)\s+streamlit\b", re.MULTILINE)


class AppFile(BaseModel):
    name: FileName
    text: Annotated[str, StringConstraints(max_length=1_000_000, pattern=r"^[^\x00]*$")] = ""


class AppContent(BaseModel):
    files: Annotated[list[AppFile], Field(max_length=MAX_FILES)]

    @model_validator(mode="after")
    def names_differ(self):
        # Some computers see no difference between App.py and app.py.
        if len({file.name.lower() for file in self.files}) < len(self.files):
            raise ValueError("Two files have the same name.")
        return self

    def text(self, name: str) -> str | None:
        return next((file.text for file in self.files if file.name == name), None)

    @property
    def needs_scripts(self) -> bool:
        """Whether its page asks for a file with a script."""
        page = self.text("index.html") or ""
        return self.streamlit or bool(re.search(r"<script[^>]*\ssrc\s*=", page, re.IGNORECASE))

    @property
    def streamlit(self) -> bool:
        return bool(IMPORTS_STREAMLIT.search(self.text("app.py") or ""))

    @property
    def can_start(self) -> bool:
        return self.text("app.py") is not None or self.text("index.html") is not None


def in_git(content: str) -> str:
    """One readable file: each line of the app's files is a line here too."""
    files = AppContent.model_validate_json(content).files
    shown = {"files": [{"name": file.name, "lines": file.text.split("\n")} for file in files]}
    return json.dumps(shown, indent=1, ensure_ascii=False) + "\n"


def from_git(text: str) -> str:
    """Raises a ValueError when it isn't an app."""
    try:
        files = [
            {"name": file["name"], "text": "\n".join(file["lines"])} for file in json.loads(text)["files"]
        ]
    except (KeyError, TypeError):
        raise ValueError("not an app") from None
    return AppContent.model_validate({"files": files}).model_dump_json()
