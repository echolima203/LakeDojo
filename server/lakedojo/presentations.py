"""PowerPoint files, from an outline that Shifu proposed and the person accepted.

The charts and the numbers come straight from the tables, read again with the person's own
rights when the file is made. Shifu only writes the words and the queries.
"""

import io
import re
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION
from pptx.enum.text import MSO_ANCHOR
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.oxml.shapes.autoshape import CT_Shape
from pptx.util import Inches, Pt
from pydantic import BaseModel, Field, StringConstraints

from .api import SignedIn, mine
from .dashboards import WAIT_SECONDS, places
from .lake import LakeError
from .statement import is_plain, understand
from .workspace import run_and_record

router = APIRouter(prefix="/api/shifu")

MAX_SLIDES = 15
MAX_BARS = 20
MAX_POINTS = 400
MAX_SERIES = 4
MAX_NUMBERS = 4
MAX_ROWS = 10
MAX_COLUMNS = 6

INK, MUTED, LINE, RED = "111111", "5F5F5C", "DDDDDB", "E63329"
# The same as in LakeDojo's own charts.
SERIES = ["257DE0", "F47230", "00B894", "F2A600"]
LEFT, WIDTH = Inches(0.75), Inches(11.83)
TOP, HEIGHT = Inches(1.75), Inches(4.85)

PLACE = re.compile(r"\{([^{}]+)\}")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ufffe\uffff]")


class Slide(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    text: Annotated[list[Annotated[str, StringConstraints(max_length=300)]], Field(max_length=6)]
    show: Literal["nothing", "numbers", "bar", "line", "table"]
    sql: Annotated[str, StringConstraints(max_length=20_000)]


class Outline(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    subtitle: Annotated[str, StringConstraints(max_length=300)]
    slides: Annotated[list[Slide], Field(min_length=1, max_length=MAX_SLIDES)]


class CantShow(Exception):
    """This result doesn't fit on the slide."""


def check(slide: Slide, result: dict | None) -> None:
    """Whether the result can be shown in the way that was asked."""
    if slide.show != "nothing" and result is None:
        raise CantShow("it needs a query.")
    if result is None:
        if PLACE.search(slide.title + " ".join(slide.text)):
            raise CantShow("braces take a value from the query of the slide, and it has none.")
        return
    columns, rows = result["columns"], result["rows"]
    if not rows:
        raise CantShow("the query gives no rows.")
    names = {column["name"] for column in columns}
    if unknown := [n for n in PLACE.findall(slide.title + " ".join(slide.text)) if n not in names]:
        raise CantShow(f"the query has no column {', '.join(unknown)}.")
    if slide.show in ("bar", "line"):
        if len(columns) < 2 or not all(_is_number(column) for column in columns[1:]):
            raise CantShow("a chart needs one column for the names or dates, then only columns with numbers.")
        if len(columns) - 1 > MAX_SERIES:
            raise CantShow(f"a chart can't have more than {MAX_SERIES} columns with numbers.")
        most = MAX_BARS if slide.show == "bar" else MAX_POINTS
        if len(rows) > most or result["more"]:
            raise CantShow(f"a {slide.show} chart can't have more than {most} rows. Group them or use LIMIT.")
    if slide.show == "numbers" and len(columns) > MAX_NUMBERS:
        raise CantShow(f"it can't show more than {MAX_NUMBERS} numbers.")
    if slide.show == "table" and len(columns) > MAX_COLUMNS:
        raise CantShow(f"a table can't have more than {MAX_COLUMNS} columns.")


def fill(text: str, result: dict | None) -> str:
    """Puts values of the first row in place of {column}."""
    if not result or not result["rows"]:
        return text
    values = {
        column["name"]: shown(value, column)
        for column, value in zip(result["columns"], result["rows"][0], strict=True)
    }
    return PLACE.sub(lambda match: values.get(match[1], match[0]), text)


def _is_number(column: dict) -> bool:
    return column["type"].endswith("number")


def _number(value: str | None) -> float | None:
    try:
        number = float(value) if value is not None else None
    except ValueError:
        return None
    return number if number is not None and abs(number) < 1e300 else None


def shown(value: str | None, column: dict, as_name: bool = False) -> str:
    """`as_name` is for the names under a chart, where a number is a year or a step."""
    if value is None:
        return "–"
    if not _is_number(column):
        return CONTROL.sub(" ", value)
    if as_name or (column["type"] == "whole number" and (column.get("plain") or is_plain(column["name"]))):
        return value
    try:
        number = Decimal(value)
        if not number.is_finite():
            return value
        if number == number.to_integral_value():
            return f"{number:,.0f}"
    except InvalidOperation:
        return value
    return f"{number:,.2f}" if abs(number) >= 1 else f"{number:.3g}"


# The file


def build(outline: Outline, results: list[dict | None], sources: list[list[str]]) -> bytes:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    _set_layouts(deck)
    first = deck.slides.add_slide(deck.slide_layouts[0])
    first.shapes.title.text = _clean(outline.title)
    if outline.subtitle.strip():
        first.placeholders[1].text = _clean(outline.subtitle)
        # Not every program takes this from the layout.
        for paragraph in first.placeholders[1].text_frame.paragraphs:
            properties = paragraph._p.get_or_add_pPr()
            properties.set("marL", "0")
            properties.set("indent", "0")
            properties.append(properties.makeelement(qn("a:buNone"), {}))
    else:
        # PowerPoint would show "Click to add text" there.
        first.placeholders[1]._element.getparent().remove(first.placeholders[1]._element)
    today = f"{datetime.now(UTC):%Y-%m-%d}"
    for slide, result, tables in zip(outline.slides, results, sources, strict=True):
        _add(deck, slide, result, f"{', '.join(tables)} · {today}" if tables else "")
    _name_notes_master(deck)
    file = io.BytesIO()
    deck.save(file)
    return file.getvalue()


def _name_notes_master(deck) -> None:
    """The library adds a master for the notes, but leaves it out of the list where programs look for it."""
    part, element = deck.part, deck.part._element
    found = [key for key, link in part.rels.items() if link.reltype == RT.NOTES_MASTER]
    if not found or element.find(qn("p:notesMasterIdLst")) is not None:
        return
    masters = element.makeelement(qn("p:notesMasterIdLst"), {})
    masters.append(masters.makeelement(qn("p:notesMasterId"), {qn("r:id"): found[0]}))
    element.find(qn("p:sldMasterIdLst")).addnext(masters)


def _clean(text: str) -> str:
    return CONTROL.sub(" ", text)


def _set_layouts(deck) -> None:
    """The library's own template is for old, square screens, and plain. The slides follow these layouts,
    so a person can still change all of them at once in PowerPoint."""
    for number, title, body in (
        (0, (LEFT, Inches(2.3), WIDTH, Inches(1.6)), (LEFT, Inches(4.15), WIDTH, Inches(1.2))),
        (1, (LEFT, Inches(0.55), WIDTH, Inches(1)), (LEFT, TOP, WIDTH, HEIGHT)),
        (5, (LEFT, Inches(0.55), WIDTH, Inches(1)), None),
    ):
        layout = deck.slide_layouts[number]
        for shape in list(layout.placeholders):
            kind = shape.placeholder_format.idx
            if kind > 1:
                shape._element.getparent().remove(shape._element)
                continue
            shape.left, shape.top, shape.width, shape.height = title if kind == 0 else body
            size = {(0, 0): 44, (0, 1): 22}.get((number, kind), 28 if kind == 0 else 20)
            _style(
                shape.text_frame,
                size,
                bold=kind == 0,
                dots=(number, kind) == (1, 1),
                color=INK if kind == 0 or number else MUTED,
            )
            shape.text_frame.vertical_anchor = (
                MSO_ANCHOR.BOTTOM if (number, kind) == (0, 0) else MSO_ANCHOR.TOP
            )
        # The red dot of LakeDojo's logo.
        dot = Inches(0.22) if number == 0 else Inches(0.14)
        top = Inches(2.35) if number == 0 else Inches(0.35)
        _dot(layout, LEFT + Inches(0.1), top, dot)


def _dot(layout, left, top, size) -> None:
    # The library can only add shapes to slides, so this one is made by hand.
    shape = CT_Shape.new_autoshape_sp(90, "Dot", "ellipse", left, top, size, size)
    layout.shapes._spTree.append(shape)
    shape.remove(shape.find(qn("p:style")))
    properties = shape.spPr
    fill = properties.makeelement(qn("a:solidFill"), {})
    color = fill.makeelement(qn("a:srgbClr"), {"val": RED})
    fill.append(color)
    properties.append(fill)
    line = properties.makeelement(qn("a:ln"), {})
    line.append(line.makeelement(qn("a:noFill"), {}))
    properties.append(line)


def _style(frame, size: int, bold: bool, dots: bool, color: str) -> None:
    """Sets how text in a placeholder of a layout looks, at its first level."""
    body = frame._txBody
    styles = body.find(qn("a:lstStyle"))
    for old in list(styles):
        styles.remove(old)
    level = styles.makeelement(
        qn("a:lvl1pPr"), {"algn": "l"} | ({"marL": "0", "indent": "0"} if bold else {})
    )
    text = level.makeelement(qn("a:defRPr"), {"sz": str(size * 100), "b": "1" if bold else "0"})
    paint = text.makeelement(qn("a:solidFill"), {})
    paint.append(paint.makeelement(qn("a:srgbClr"), {"val": color}))
    text.append(paint)
    level.append(text)
    styles.append(level)


def _add(deck, slide: Slide, result: dict | None, source: str) -> None:
    texts = [_clean(fill(text, result)) for text in slide.text if text.strip()]
    page = deck.slides.add_slide(deck.slide_layouts[1 if texts else 5])
    page.shapes.title.text = _clean(fill(slide.title, result))
    left, width = LEFT, WIDTH
    if texts:
        body = page.placeholders[1]
        if slide.show != "nothing":
            # The words on the left, what they are about on the right.
            body.left, body.top, body.width, body.height = LEFT, TOP, Inches(3.7), HEIGHT
            left, width = Inches(4.75), Inches(7.83)
        frame = body.text_frame
        frame.word_wrap = True
        for i, text in enumerate(texts):
            paragraph = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            paragraph.text = text
            paragraph.space_after = Pt(10)
            if slide.show != "nothing":
                paragraph.font.size = Pt(18)
    if result and slide.show != "nothing":
        {"numbers": _numbers, "table": _table}.get(slide.show, _chart)(page, slide, result, left, width)
    if source:
        _text(page, source, LEFT, Inches(6.8), WIDTH, Inches(0.35), 11, MUTED)
    if slide.sql.strip():
        page.notes_slide.notes_text_frame.text = _clean(slide.sql)


def _text(page, text: str, left, top, width, height, size: int, color: str, bold: bool = False) -> None:
    frame = page.shapes.add_textbox(left, top, width, height).text_frame
    frame.word_wrap = True
    paragraph = frame.paragraphs[0]
    paragraph.text = text
    paragraph.font.size, paragraph.font.bold = Pt(size), bold
    paragraph.font.color.rgb = RGBColor.from_string(color)


def _numbers(page, slide: Slide, result: dict, left, width) -> None:
    columns = result["columns"]
    each = width // len(columns)
    values = [shown(v, c) for v, c in zip(result["rows"][0], columns, strict=True)]
    # The longest one decides, so that they all look the same.
    size = max(20, min(60, int(each / Inches(1) * 118 / max(4, *map(len, values)))))
    for i, (column, value) in enumerate(zip(columns, values, strict=True)):
        _text(page, value, left + i * each, Inches(2.6), each, Inches(1.2), size, INK, bold=True)
        _text(page, _clean(column["name"]), left + i * each, Inches(3.8), each, Inches(0.9), 18, MUTED)


def _table(page, slide: Slide, result: dict, left, width) -> None:
    columns, rows = result["columns"], result["rows"][:MAX_ROWS]
    row_height = Inches(0.4)
    height = row_height * (len(rows) + 1)
    table = page.shapes.add_table(len(rows) + 1, len(columns), left, TOP, width, height).table
    # Room for each column by its longest text, within reason.
    longest = [
        max(6, *(min(30, len(shown(row[x], column))) for row in rows), min(30, len(column["name"])))
        for x, column in enumerate(columns)
    ]
    for x, length in enumerate(longest):
        table.columns[x].width = int(width * length / sum(longest))
    # Plain, with a line under each row, as in LakeDojo.
    table._tbl.tblPr.find(qn("a:tableStyleId")).text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"
    table.horz_banding = False
    for y, row in enumerate([[c["name"] for c in columns], *rows]):
        for x, (value, column) in enumerate(zip(row, columns, strict=True)):
            cell = table.cell(y, x)
            text = _clean(value) if y == 0 else shown(value, column)
            limit = int(table.columns[x].width / Inches(1) * 9.5) - 2
            cell.text = text if len(text) <= limit else text[: limit - 1] + "…"
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            paragraph = cell.text_frame.paragraphs[0]
            paragraph.font.size, paragraph.font.bold = Pt(14), y == 0
            paragraph.font.color.rgb = RGBColor.from_string(INK)
            if _is_number(column):
                paragraph._p.get_or_add_pPr().set("algn", "r")
            _underline(cell)
    if len(result["rows"]) > MAX_ROWS or result["more"]:
        count = f"{len(result['rows']):,}{'+' if result['more'] else ''}"
        _text(page, f"{MAX_ROWS} / {count}", left, TOP + height, width, Inches(0.35), 12, MUTED)


def _underline(cell) -> None:
    properties = cell._tc.get_or_add_tcPr()
    line = properties.makeelement(qn("a:lnB"), {"w": "9525"})
    paint = line.makeelement(qn("a:solidFill"), {})
    paint.append(paint.makeelement(qn("a:srgbClr"), {"val": LINE}))
    line.append(paint)
    properties.insert(0, line)


def _chart(page, slide: Slide, result: dict, left, width) -> None:
    names, *series = result["columns"]
    rows = result["rows"]
    labels = [_category(row[0], names) for row in rows]
    days = all(isinstance(label, date) for label in labels) and len(set(labels)) == len(labels)
    if not days:
        labels = [shown(row[0], names, as_name=True)[:60] for row in rows]
    # Long names don't fit under a bar.
    lying = slide.show == "bar" and not days and max(map(len, labels)) > (12 if len(rows) <= 6 else 6)
    values = [[_number(row[i]) for row in rows] for i in range(1, len(series) + 1)]
    whole = all(v is None or v == int(v) for column in values for v in column)
    small = not whole and all(v is None or abs(v) < 1 for column in values for v in column)
    large = any(v is not None and abs(v) >= 1000 for column in values for v in column)
    data = CategoryChartData(number_format="#,##0" if whole or large else "0.000" if small else "#,##0.00")
    data.categories = labels
    for column, found in zip(series, values, strict=True):
        data.add_series(_clean(column["name"]), found)
    kind = (
        XL_CHART_TYPE.LINE
        if slide.show == "line"
        else XL_CHART_TYPE.BAR_CLUSTERED
        if lying
        else XL_CHART_TYPE.COLUMN_CLUSTERED
    )
    frame = page.shapes.add_chart(kind, left, TOP, width, HEIGHT, data)
    frame._element.nvGraphicFramePr.cNvPr.set("descr", _clean(fill(slide.title, result)))
    chart = frame.chart
    chart.has_title = False
    chart.font.size, chart.font.color.rgb = Pt(14), RGBColor.from_string(MUTED)
    chart.has_legend = len(series) > 1
    if chart.has_legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.TOP, False
    plot = chart.plots[0]
    for one, color in zip(plot.series, SERIES, strict=False):
        if slide.show == "line":
            one.smooth = False
            one.format.line.width = Pt(2.5)
            one.format.line.color.rgb = RGBColor.from_string(color)
            one.marker.style = XL_MARKER_STYLE.NONE
        else:
            one.invert_if_negative = False
            one.format.fill.solid()
            one.format.fill.fore_color.rgb = RGBColor.from_string(color)
    chart.category_axis.has_major_gridlines = False
    chart.category_axis.format.line.color.rgb = RGBColor.from_string(LINE)
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    if days:
        monthly = len(labels) > 1 and all(label.day == 1 for label in labels)
        chart.category_axis.tick_labels.number_format = "mmm yyyy" if monthly else "d mmm yyyy"
        chart.category_axis.tick_labels.number_format_is_linked = False
        if monthly:
            _by_month(chart.category_axis)
    chart.value_axis.major_gridlines.format.line.color.rgb = RGBColor.from_string(LINE)
    chart.value_axis.format.line.fill.background()
    if slide.show == "bar":
        # Otherwise PowerPoint can cut off the bars, and small differences look large.
        found = [v for column in values for v in column if v is not None]
        if min(found, default=0) >= 0:
            chart.value_axis.minimum_scale = 0
        elif max(found) <= 0:
            chart.value_axis.maximum_scale = 0
        plot.gap_width, plot.overlap = 60, -5 if len(series) > 1 else 0
        chart.category_axis.reverse_order = lying
        if len(series) == 1:
            # The numbers stand on the bars, so the axis has nothing to add.
            plot.has_data_labels = True
            plot.data_labels.font.color.rgb = RGBColor.from_string(INK)
            chart.value_axis.visible = False
            chart.value_axis.has_major_gridlines = False


def _by_month(axis) -> None:
    """Otherwise each day has a place on the axis, and bars for months are as thin as a day."""
    element = axis._element
    for name in ("c:baseTimeUnit", "c:majorUnit", "c:majorTimeUnit"):
        if (old := element.find(qn(name))) is not None:
            element.remove(old)
    # These come at the end, in this order.
    element.append(element.makeelement(qn("c:baseTimeUnit"), {"val": "months"}))


def _category(value: str | None, column: dict) -> date | str | None:
    if column["type"] != "date" or value is None:
        return value
    try:
        return date.fromisoformat(value)
    except ValueError:
        return value


# Making one


@router.post("/questions/{question_id}/presentations/{presentation_id}")
def make(question_id: int, presentation_id: str, user: SignedIn, request: Request):
    state = request.app.state
    with state.pool.connection() as db:
        found = db.execute(
            """SELECT events FROM questions q JOIN chats c ON c.id = chat_id
               WHERE q.id = %s AND c.user_id = %s AND c.workspace_id = %s""",
            [question_id, *mine(user)],
        ).fetchone()
    proposal = next(
        (e for e in found["events"] if e["type"] == "presentation" and e["id"] == presentation_id)
        if found
        else iter(()),
        None,
    )
    if not proposal:
        raise HTTPException(404, "This presentation does not exist any more.")
    outline = Outline.model_validate(proposal["outline"])
    if not places.acquire(timeout=WAIT_SECONDS):
        raise HTTPException(503, "LakeDojo is busy. Try again in a moment.")
    try:
        results, sources = read(
            outline, lambda sql: run_and_record(state, user, uuid.uuid4(), sql, for_job=True, source="shifu")
        )
    except LakeError as problem:
        raise HTTPException(409, str(problem)) from None
    finally:
        places.release()
    return Response(
        build(outline, results, sources),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )


def read(outline: Outline, run: Callable[[str], dict]) -> tuple[list[dict | None], list[list[str]]]:
    results, sources = [], []
    for number, slide in enumerate(outline.slides, 1):
        result, tables = None, []
        if slide.sql.strip():
            tables = sorted(".".join(table) for table in understand(slide.sql).reads)
            result = run(slide.sql)
            if result["status"] != "done":
                raise LakeError(f"Slide {number}: {result['error'] or 'this was stopped.'}")
        try:
            check(slide, result)
        except CantShow as problem:
            raise LakeError(f"Slide {number}: {problem}") from None
        results.append(result)
        sources.append(tables)
    return results, sources
