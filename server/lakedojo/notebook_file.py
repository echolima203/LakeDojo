"""Notebooks as Jupyter files (.ipynb), so that other tools and GitHub can show them.

What the cells showed is left out: it can hold data that should not be in Git.
"""

import json
import re

from pydantic import ValidationError

from .notebook_cells import Cell, Notebook

CELL_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
# The first line of a cell in another language. Databricks writes one %.
MAGIC = re.compile(r"%%?(sql|rust)[ \t]*(?:\r?\n|$)")


def to_file(content: str) -> str:
    cells = [_to_jupyter(cell) for cell in Notebook.model_validate_json(content).cells]
    kernel = {"display_name": "Python 3", "language": "python", "name": "python3"}
    file = {
        "cells": cells,
        "metadata": {"kernelspec": kernel, "language_info": {"name": "python"}},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    return json.dumps(file, indent=1, ensure_ascii=False) + "\n"


def _to_jupyter(cell: Cell) -> dict:
    own = {"name": cell.name} if cell.name else {}
    if cell.chart:
        own["chart"] = cell.chart.model_dump()
    source = f"%%{cell.type}\n{cell.source}" if cell.type in ("sql", "rust") else cell.source
    made = {
        "cell_type": "markdown" if cell.type == "text" else "code",
        "id": cell.id,
        "metadata": {"lakedojo": own} if own else {},
        "source": source.splitlines(keepends=True),
    }
    return made if cell.type == "text" else made | {"execution_count": None, "outputs": []}


def from_file(text: str) -> str | None:
    """None when this is not a notebook that LakeDojo can read."""
    try:
        file = json.loads(text)
        language = file.get("metadata", {}).get("kernelspec", {}).get("language", "")
        cells, used = [], set()
        for number, cell in enumerate(file["cells"], 1):
            source = cell["source"]
            source = "".join(source) if isinstance(source, list) else source
            kind = "rust" if str(language).lower() == "rust" else "python"
            if cell["cell_type"] != "code":
                kind = "text"
            elif magic := MAGIC.match(source):
                kind, source = magic[1], source[magic.end() :]
            cell_id = cell.get("id")
            if not isinstance(cell_id, str) or not CELL_ID.fullmatch(cell_id) or cell_id in used:
                cell_id = f"git{number}"
            used.add(cell_id)
            own = cell.get("metadata", {}).get("lakedojo", {})
            made = {"id": cell_id, "type": kind, "source": source, "name": own.get("name", "")}
            cells.append(made | {"chart": own.get("chart")})
        return Notebook.model_validate({"cells": cells}).model_dump_json(exclude_none=True)
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError, RecursionError):
        return None
