"""A dashboard as an email: its numbers and tables, and the charts as tables with bars.

Many mail programs block pictures and scripts, so there are none in it.
"""

import re
from datetime import date, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from .dashboard_content import Dashboard, Filter, Widget
from .presentations import shown

ROWS = 20
ONLY_ON_THE_PAGE = ("scatter", "histogram")
PERIODS = {
    "": "all time", "7": "last 7 days", "30": "last 30 days", "90": "last 90 days", "month": "this month",
    "year": "this year",
}  # fmt: skip

INK, QUIET, LINE, BAR = "#16181d", "#6b6f76", "#e4e4e0", "#c9d6ea"
FONT = "font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif"


def values_of(filters: list[Filter], zone: str) -> dict[str, str | None]:
    """What the filters give to the SQL when nobody chose anything, as valuesOf in dashboards.tsx."""
    today, values = datetime.now(ZoneInfo(zone)).date(), {}
    for one in filters:
        if one.type != "dates":
            values[one.name] = None
            continue
        first, last = date(1, 1, 1), today
        if one.preset.isdigit():
            first = today - timedelta(days=int(one.preset) - 1)
        elif one.preset == "month":
            first = today.replace(day=1)
        elif one.preset == "year":
            first = today.replace(month=1, day=1)
        else:
            last = date(9999, 12, 31)
        values |= {f"{one.name}_from": first.isoformat(), f"{one.name}_to": last.isoformat()}
    return values


def _is_number(column: dict) -> bool:
    return column["type"].endswith("number")


def _place(columns: list[dict], name: str) -> int | None:
    return next((i for i, column in enumerate(columns) if column["name"] == name), None)


def _counter(widget: Widget, result: dict) -> str:
    columns = result["columns"]
    first_number = next((i for i, column in enumerate(columns) if _is_number(column)), 0)
    chosen = _place(columns, widget.y[0]) if widget.y else None
    at = first_number if chosen is None else chosen
    return shown(result["rows"][0][at] if result["rows"] else None, columns[at])


def _chosen(widget: Widget, columns: list[dict]) -> list[int]:
    """The columns that a chart shows, as far as they are written down in it."""
    if widget.type == "table":
        return list(range(len(columns)))
    names = [name for name in (widget.x, widget.split, *widget.y) if name]
    places = [at for name in dict.fromkeys(names) if (at := _place(columns, name)) is not None]
    has_numbers = any(_is_number(columns[at]) for at in places if columns[at]["name"] in widget.y)
    return places if has_numbers else list(range(len(columns)))


def _bars(widget: Widget, columns: list[dict], places: list[int], rows: list[list]) -> int | None:
    """The one column of a chart that gets a bar behind each number."""
    if widget.type in ("table", "heatmap", "pivot"):
        return None
    numbers = [at for at in places if _is_number(columns[at]) and columns[at]["name"] != widget.x]
    if len(numbers) > 1 and numbers[0] == places[0]:
        numbers = numbers[1:]  # the first one is what the chart is about, such as a year
    if len(numbers) != 1 or any(_float(row[numbers[0]]) < 0 for row in rows):
        return None
    return numbers[0]


def _float(value: str | None) -> float:
    try:
        return float(value or 0)
    except ValueError:
        return 0


def _table(widget: Widget, result: dict) -> str:
    columns, rows = result["columns"], result["rows"]
    if not rows:
        return f'<p style="margin:0;color:{QUIET}">Nothing found.</p>'
    # The end of a line is what is new.
    from_the_end = widget.type in ("line", "area", "combo")
    some = rows[-ROWS:] if from_the_end else rows[:ROWS]
    places = _chosen(widget, columns)
    bar = _bars(widget, columns, places, some)
    most = max((_float(row[bar]) for row in some), default=0) if bar is not None else 0
    head = "".join(
        f'<th style="padding:4px 12px 4px 0;text-align:{"right" if _is_number(columns[at]) else "left"};'
        f'color:{QUIET};font-weight:normal;border-bottom:1px solid {LINE}">{escape(columns[at]["name"])}</th>'
        for at in places
    ) + ('<th style="width:40%"></th>' if bar is not None else "")
    lines = []
    for row in some:
        cells = "".join(
            f'<td style="padding:4px 12px 4px 0;text-align:{"right" if _is_number(columns[at]) else "left"};'
            f'border-bottom:1px solid {LINE}">'
            f"{escape(shown(row[at], columns[at], as_name=columns[at]['name'] == widget.x))}</td>"
            for at in places
        )
        if bar is not None:
            width = round(_float(row[bar]) / most * 100) if most else 0
            cells += (
                f'<td style="border-bottom:1px solid {LINE}"><div style="background:{BAR};height:12px;'
                f'width:{width}%;font-size:0">&nbsp;</div></td>'
            )
        lines.append(f"<tr>{cells}</tr>")
    note = ""
    if len(rows) > len(some) or result["more"]:
        which = "last" if from_the_end else "first"
        of = "more than 1,000" if result["more"] else f"{len(rows):,}"
        note = (
            f'<p style="margin:8px 0 0;color:{QUIET};font-size:13px">The {which} {len(some)} of {of} rows</p>'
        )
    return (
        '<table cellspacing="0" cellpadding="0" style="border-collapse:collapse;width:100%;font-size:14px">'
        f"<tr>{head}</tr>{''.join(lines)}</table>{note}"
    )


def _widget(widget: Widget, result: dict) -> tuple[str, str]:
    """As HTML, and as a line of text."""
    if result["status"] != "done":
        said = result["error"] or "This could not be shown."
        return f'<p style="margin:0;color:{QUIET}">{escape(said)}</p>', said
    if widget.type == "counter":
        number = _counter(widget, result)
        return f'<p style="margin:0;font-size:32px;font-weight:600">{escape(number)}</p>', number
    if widget.type in ONLY_ON_THE_PAGE or (widget.type == "map" and widget.lat):
        said = "This chart is on the dashboard."
        return f'<p style="margin:0;color:{QUIET}">{said}</p>', said
    count = len(result["rows"])
    return _table(widget, result), f"{count:,} {'row' if count == 1 else 'rows'}"


def write(
    name: str, dashboard: Dashboard, results: list[dict], sender: str, link: str, zone: str
) -> tuple[str, str]:
    """The text and the HTML of the email."""
    moment = datetime.now(ZoneInfo(zone))
    when = f"{moment.day} {moment:%B %Y, %H:%M}"
    periods = [f"{one.label or one.name}: {PERIODS[one.preset]}" for one in dashboard.filters if one.preset]
    about = ". ".join([f"Numbers of {when}", *periods])
    parts, lines = [], []
    for widget, result in zip(dashboard.widgets, results, strict=True):
        html, text = _widget(widget, result)
        parts.append(
            f'<div style="background:#ffffff;border:1px solid {LINE};border-radius:10px;padding:16px;'
            f'margin:0 0 12px"><h2 style="margin:0 0 8px;font-size:15px">{escape(widget.title)}</h2>'
            f"{html}</div>"
        )
        lines.append(f"{widget.title}: {text}")
    end = f"{sender} sends you this from LakeDojo. To stop it, open the dashboard and choose Email."
    button = (
        f'<p style="margin:20px 0"><a href="{escape(link)}" style="background:{INK};color:#ffffff;'
        'padding:10px 18px;border-radius:8px;text-decoration:none">Open the dashboard</a></p>'
        if link
        else ""
    )
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
        f'<body style="margin:0;background:#f6f6f4;color:{INK};{FONT}">'
        f'<div style="max-width:680px;margin:0 auto;padding:24px 16px">'
        f'<h1 style="margin:0 0 4px;font-size:22px">{escape(name)}</h1>'
        f'<p style="margin:0 0 20px;color:{QUIET};font-size:14px">{escape(about)}</p>'
        f"{''.join(parts)}{button}"
        f'<p style="color:{QUIET};font-size:12px">{escape(end)}</p></div></body></html>'
    )
    text = "\n\n".join(part for part in (about, "\n".join(lines), link, end) if part)
    return re.sub(r"[\x00-\x08\x0b-\x1f]", " ", text), re.sub(r"[\x00-\x08\x0b-\x1f]", " ", html)
