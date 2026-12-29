"""What a dashboard is made of."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from .charts import Chart, ChartType, Label
from .notebook_cells import CellId, Source

# In the SQL of a widget this is $name.
FilterName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,40}$")]


Column = Annotated[str, StringConstraints(max_length=300)]


class ChosenValue(BaseModel):
    how: Literal["sum", "avg", "count", "different", "min", "max"]
    column: Column = ""


class ChosenFilter(BaseModel):
    name: FilterName
    type: Literal["choice", "text", "dates"]
    column: Column


class Choice(BaseModel):
    """What someone chose for a widget without writing SQL. The app makes the SQL of it, in widget-sql.ts."""

    table: Annotated[list[Column], Field(min_length=2, max_length=3)]
    group: Column = ""
    step: Literal["", "day", "week", "month", "quarter", "year"] = ""
    values: Annotated[list[ChosenValue], Field(max_length=8)] = []
    split: Column = ""
    lat: Column = ""
    lon: Column = ""
    columns: Annotated[list[Column], Field(max_length=2000)] = []
    most: Annotated[int, Field(ge=0, le=1000)] = 0
    filters: Annotated[list[ChosenFilter], Field(max_length=10)] = []


class Widget(Chart):
    id: CellId
    type: Literal["table", "counter"] | ChartType
    title: Label
    sql: Source
    width: Literal["third", "half", "full"] = "half"
    choice: Choice | None = None


class Filter(BaseModel):
    name: FilterName
    label: Label
    type: Literal["choice", "text", "dates"]
    """"dates" is a period, and gives $name_from and $name_to."""
    sql: Source = ""
    """For "choice": its first column has the values to choose from."""
    preset: Literal["", "7", "30", "90", "month", "year"] = ""


def _unique(things: list) -> list:
    keys = [getattr(thing, "id", None) or thing.name for thing in things]
    if len(set(keys)) != len(keys):
        raise ValueError("two have the same name")
    return things


class Dashboard(BaseModel):
    widgets: Annotated[list[Widget], Field(max_length=50), AfterValidator(_unique)] = []
    filters: Annotated[list[Filter], Field(max_length=10), AfterValidator(_unique)] = []
