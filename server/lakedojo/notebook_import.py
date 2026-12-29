"""Notebooks from elsewhere: Jupyter files, and what Databricks exports.

Databricks marks a cell in another language with a line such as %sql, and has a language for the
whole notebook. Its .py and .sql files are the same notebook as plain code with comments.
"""

import json
import re

from pydantic import ValidationError

from .notebook_cells import Cell, Notebook
from .notebook_file import CELL_ID

DATABRICKS = "application/vnd.databricks.v1+"
SOURCE_FILE = re.compile(r"(#|--|//) Databricks notebook source[ \t]*\r?\n")
MAGIC = re.compile(r"\s*%%?([a-zA-Z]+)\b[ \t]*(?:\r?\n)?")
# Databricks needs this after %pip install.
RESTART = re.compile(r"^((?:dbutils\.library\.restartPython\(\)|%restart_python))[ \t]*$", re.M)
KINDS = {"sql": "sql", "rust": "rust", "python": "python", "py": "python", "md": "text", "markdown": "text"}
# LakeDojo can't run these. They stay readable, as text.
OTHERS = {
    "scala": "Scala", "r": "R", "sh": "shell commands", "bash": "shell commands", "fs": "%fs",
    "run": "%run", "javascript": "JavaScript", "js": "JavaScript", "html": "HTML",
}  # fmt: skip


class NotANotebook(Exception):
    pass


def read_notebook(text: str) -> tuple[str, list[str]]:
    """The contents for LakeDojo, and what the person should know about it."""
    text = text.removeprefix("\ufeff").replace("\x00", "")
    found = SOURCE_FILE.match(text)
    try:
        raw = _from_source(text[found.end() :], found[1]) if found else _from_jupyter(text)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise NotANotebook(
            "This is not a notebook that LakeDojo can read. In Databricks, export it as "
            '"IPython notebook" or "Source file".'
        ) from None
    cells, others, ids = [], set(), set()
    for number, (language, source, about) in enumerate(raw, 1):
        kind = language
        if language != "text" and (magic := MAGIC.match(source)):
            word = magic[1].lower()
            if word in KINDS:
                kind, source = KINDS[word], source[magic.end() :]
            elif word in OTHERS:
                kind = "other"
                others.add(OTHERS[word])
        elif language not in ("text", *KINDS.values()):
            kind = "other"
            others.add(OTHERS.get(language, language))
        if kind == "other":
            fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`+", source))])
            kind, source = "text", f"{fence}\n{source.strip()}\n{fence}"
        cell_id = about.get("id")
        if not isinstance(cell_id, str) or not CELL_ID.fullmatch(cell_id) or cell_id in ids:
            cell_id = f"import{number}"
        ids.add(cell_id)
        own = about.get("lakedojo", {})
        cells.append(
            {"id": cell_id, "type": kind, "source": source.strip("\r\n"), "name": own.get("name", "")}
            | ({"chart": own["chart"]} if own.get("chart") else {})
        )
        if title := about.get("title"):
            cells.insert(-1, {"id": f"title{number}", "type": "text", "source": f"### {title}"})
    try:
        notebook = Notebook.model_validate({"cells": cells})
    except ValidationError:
        raise NotANotebook("A cell of this notebook is too long, or not valid.") from None
    if not notebook.cells:
        raise NotANotebook("This notebook is empty.")
    _name_results(notebook.cells)
    for cell in notebook.cells:
        if cell.type == "python":
            cell.source = RESTART.sub(r"# \1  (not needed here)", cell.source)
    return notebook.model_dump_json(exclude_none=True), _notes(notebook.cells, others)


def _from_jupyter(text: str) -> list[tuple[str, str, dict]]:
    file = json.loads(text)
    about = file.get("metadata", {})
    language = about.get(f"{DATABRICKS}notebook", {}).get("language")
    language = language or about.get("kernelspec", {}).get("language") or "python"
    raw = []
    for cell in file["cells"]:
        source = cell["source"]
        source = "".join(source) if isinstance(source, list) else source
        meta = cell.get("metadata", {})
        title = meta.get(f"{DATABRICKS}cell", {})
        own = {
            "id": cell.get("id"),
            "lakedojo": meta.get("lakedojo", {}),
            "title": title.get("title") if title.get("showTitle") else None,
        }
        kind = str(language).lower() if cell["cell_type"] == "code" else "text"
        raw.append((KINDS.get(kind, kind), source, own))
    return raw


def _from_source(text: str, mark: str) -> list[tuple[str, str, dict]]:
    language = {"#": "python", "--": "sql", "//": "scala"}[mark]
    raw = []
    for part in re.split(rf"^{mark} COMMAND -+[ \t]*\r?$", text, flags=re.M):
        title = re.search(rf"^{mark} DBTITLE \d+,(.*)$", part, flags=re.M)
        part = re.sub(rf"^{mark} DBTITLE .*$\n?", "", part, flags=re.M)
        part = re.sub(rf"^{mark} MAGIC ?", "", part, flags=re.M).strip()
        if part:
            raw.append((language, part, {"title": title[1].strip() if title else None}))
    return raw


def _name_results(cells: list[Cell]) -> None:
    """Python finds the result of a SQL cell by its name. In Databricks that is always _sqldf."""
    same = any("_sqldf" in cell.source for cell in cells if cell.type == "python")
    taken = {cell.name for cell in cells}
    for cell in cells:
        if cell.type != "sql" or cell.name:
            continue
        numbers = ("" if n == 1 else str(n) for n in range(1, len(cells) + 2))
        cell.name = "_sqldf" if same else next(f"df{n}" for n in numbers if f"df{n}" not in taken)
        taken.add(cell.name)


def _notes(cells: list[Cell], others: set[str]) -> list[str]:
    python = "\n".join(cell.source for cell in cells if cell.type == "python")
    notes = []
    if others:
        notes.append(f"LakeDojo can't run {', '.join(sorted(others))}. Those cells are now text.")
    if re.search(r"\bspark\.", python):
        notes.append(
            "Some Python cells use Spark, which LakeDojo doesn't have. Read tables in a SQL cell instead: "
            "Python gets its result as a pandas DataFrame."
        )
    if re.search(r"^(?!# dbutils\.library).*\bdbutils\b", python, re.M):
        notes.append("Some Python cells use dbutils, which only Databricks has.")
    if any(re.search(r"\b\w+\.\w+\.\w+\b", cell.source) for cell in cells if cell.type == "sql"):
        notes.append("Tables here are written as schema.table, without the catalog in front.")
    return notes
