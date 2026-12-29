"""What a notebook is made of."""

import keyword
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, StringConstraints

from .charts import Chart

CellId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
Source = Annotated[str, StringConstraints(max_length=200_000, pattern=r"^[^\x00]*$")]


def _python_name(name: str) -> str:
    if name and (not name.isidentifier() or keyword.iskeyword(name) or name.startswith("__")):
        raise ValueError("not a Python name")
    return name


PythonName = Annotated[str, StringConstraints(max_length=60), AfterValidator(_python_name)]


class Cell(BaseModel):
    id: CellId
    type: Literal["sql", "python", "rust", "text"]
    source: Source
    name: str = ""
    """What a SQL result is called in Python. Checked only when the cell runs."""
    chart: Chart | None = None
    """How its table is shown. None is as a table."""


class Notebook(BaseModel):
    cells: Annotated[list[Cell], AfterValidator(lambda cells: _unique(cells))]


def _unique(cells: list[Cell]) -> list[Cell]:
    if len({cell.id for cell in cells}) != len(cells):
        raise ValueError("two cells have the same id")
    return cells
