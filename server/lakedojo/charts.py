"""How a result is drawn. The web app does the drawing, in charts.tsx and the files beside it."""

from typing import Annotated, Literal, get_args

from pydantic import BaseModel, Field, StringConstraints, model_serializer

Label = Annotated[str, StringConstraints(max_length=200)]
ChartType = Literal[
    "bar", "stacked", "hbar", "line", "area", "combo", "pie", "donut", "scatter", "histogram", "heatmap",
    "pivot", "map",
]  # fmt: skip


class Chart(BaseModel):
    """Columns of the result. The app chooses those that are left out."""

    type: ChartType
    x: Label = ""
    y: Annotated[list[Label], Field(max_length=8)] = []
    split: Label = ""
    """A column whose values each become a series."""
    lat: Label = ""
    lon: Label = ""
    """With both, a map shows points. Otherwise it colors the countries in x."""
    labels: bool = False
    """Writes the values on a map."""

    @model_serializer(mode="wrap")
    def _short(self, dump):
        """Without a choice that was added later, so that older notebooks don't change in Git."""
        made = dump(self)
        return made if self.labels else {name: value for name, value in made.items() if name != "labels"}


# For Shifu
DESCRIPTION = """\
Draws the result as a chart. Leave it out for a table. Columns are names from the result. An empty \
name lets LakeDojo choose"""
SCHEMA = {
    "type": "object",
    "description": DESCRIPTION,
    "properties": {
        "type": {"type": "string", "enum": list(get_args(ChartType))},
        "x": {
            "type": "string",
            "description": "What each bar, point, slice, column of a heatmap or row of a pivot is. For a "
            "map, the country",
        },
        "y": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The numbers. For combo, the last one becomes the line",
        },
        "split": {
            "type": "string",
            "description": "A color for each value of this column. For a heatmap its rows, for a pivot its "
            "columns",
        },
        "lat": {"type": "string", "description": "For points on a map. Otherwise empty"},
        "lon": {"type": "string", "description": "For points on a map. Otherwise empty"},
        "labels": {"type": "boolean", "description": "For a map: writes the values on it"},
    },
    "required": ["type", "x", "y"],
    "additionalProperties": False,
}
