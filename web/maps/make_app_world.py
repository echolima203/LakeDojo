"""Makes notebooks/in_app/maps.json, so that maps of Plotly work in apps, which have no internet.

python make_app_world.py

It turns the projected shapes of web/src/world.json back into longitude and latitude, as TopoJSON.
Plotly gets this file for every part of the world and every resolution (lakedojo_page.py).
"""

import json
import math
import re
from pathlib import Path

ROOT = next(folder for folder in Path(__file__).resolve().parents if (folder / "web").is_dir())
A, B, C, D = 1.340264, -0.081106, 0.000893, 0.003796


def back(x: float, y: float) -> tuple[float, float]:
    """The Equal Earth projection the other way round, with the numbers of make_world.py."""
    x, y = (x / 100 - 500) / 184.7, (245 - y / 100) / 184.7
    t = y
    for _ in range(12):
        miss = t * (D * t**8 + C * t**6 + B * t**2 + A) - y
        t -= miss / (9 * D * t**8 + 7 * C * t**6 + 3 * B * t**2 + A)
    lon = x * 3 * (9 * D * t**8 + 7 * C * t**6 + 3 * B * t**2 + A) / (2 * math.sqrt(3) * math.cos(t))
    lat = math.asin(max(-1, min(1, 2 * math.sin(t) / math.sqrt(3))))
    return round(max(-180, min(180, math.degrees(lon))), 2), round(math.degrees(lat), 2)


def rings(path: str):
    for part in re.findall(r"M([^Mz]+)z?", path):
        start, *steps = re.split(r"l", part)
        numbers = [int(n) for n in re.findall(r"-?\d+", start + " " + " ".join(steps))]
        x, y = numbers[:2]
        ring = [(x, y)]
        for dx, dy in zip(numbers[2::2], numbers[3::2], strict=True):
            x, y = x + dx, y + dy
            ring.append((x, y))
        ring = [back(*point) for point in ring]
        area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))
        # Clockwise, as d3 and Plotly want it. Otherwise they fill everything around the country.
        yield [*ring, ring[0]] if area < 0 else [*ring[::-1], ring[-1]]


arcs, countries = [], []
for country in json.loads((ROOT / "web/src/world.json").read_text()):
    codes = [code for code in country["codes"] if re.fullmatch(r"[A-Z]{3}", code)]
    shapes = []
    for ring in rings(country["path"]):
        shapes.append([[len(arcs)]])
        arcs.append(ring)
    about = {"id": codes[0] if codes else country["name"], "properties": {"name": country["name"]}}
    countries.append({"type": "MultiPolygon", "arcs": shapes, **about})


def group(geometries: list[dict]) -> dict:
    return {"type": "GeometryCollection", "geometries": geometries}


# The layers that Plotly asks for. LakeDojo has no shapes for the last four.
layers = {
    "countries": group(countries),
    "land": group([{"type": "MultiPolygon", "arcs": [[[n]] for n in range(len(arcs))]}]),
    "coastlines": group([{"type": "MultiLineString", "arcs": [[n] for n in range(len(arcs))]}]),
    **{name: group([]) for name in ("ocean", "lakes", "rivers", "subunits")},
}
target = ROOT / "notebooks/in_app/maps.json"
target.write_text(
    json.dumps({"type": "Topology", "objects": layers, "arcs": arcs}, ensure_ascii=False, separators=(",", ":"))
)
