"""Makes web/src/world.json, the countries on LakeDojo's maps.

The shapes come from Natural Earth (public domain). To make the file again:

  curl -O https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson
  npx mapshaper@0.6 ne_50m_admin_0_countries.geojson -filter 'ADM0_A3!="ATA" && ADM0_A3!="KAS"' \\
    -simplify weighted 22% keep-shapes -clean -o small.geojson precision=0.001
  python web/maps/make_world.py small.geojson
"""

import json
import sys
from math import asin, cos, radians, sin, sqrt
from pathlib import Path

LANGUAGES = ("EN", "FR", "DE", "ES", "IT", "NL", "PT")
# What people and databases also write. Natural Earth has the other names.
ALSO = {
    "USA": ["USA", "U.S.", "U.S.A.", "America"],
    "GBR": ["UK", "U.K.", "Great Britain", "United Kingdom of Great Britain and Northern Ireland"],
    "CZE": ["Czech Republic"],
    "KOR": ["Korea", "Republic of Korea", "Korea, Republic of", "Korea, South"],
    "PRK": ["Korea, Democratic People's Republic of", "Korea, North"],
    "RUS": ["Russian Federation"],
    "IRN": ["Iran, Islamic Republic of", "Iran (Islamic Republic of)"],
    "SYR": ["Syrian Arab Republic"],
    "VNM": ["Viet Nam"],
    "LAO": ["Lao People's Democratic Republic", "Lao PDR"],
    "TZA": ["Tanzania", "Tanzania, United Republic of", "United Republic of Tanzania"],
    "VEN": ["Venezuela, Bolivarian Republic of", "Venezuela, RB", "Venezuela (Bolivarian Republic of)"],
    "BOL": ["Bolivia, Plurinational State of", "Bolivia (Plurinational State of)"],
    "MDA": ["Moldova, Republic of", "Republic of Moldova"],
    "MKD": ["Macedonia", "North Macedonia", "Republic of North Macedonia"],
    "TWN": ["Taiwan, Province of China", "Chinese Taipei"],
    "COD": ["Congo, Dem. Rep.", "Congo, The Democratic Republic of the", "DR Congo", "Democratic Republic of Congo",
            "Congo-Kinshasa", "DRC"],
    "COG": ["Congo, Rep.", "Republic of the Congo", "Congo-Brazzaville"],
    "CIV": ["Ivory Coast", "Cote d'Ivoire"],
    "SWZ": ["Swaziland", "Eswatini"],
    "TUR": ["Turkey", "Turkiye"],
    "MMR": ["Burma", "Myanmar"],
    "CPV": ["Cape Verde", "Cabo Verde"],
    "TLS": ["East Timor", "Timor-Leste"],
    "EGY": ["Egypt, Arab Rep."],
    "YEM": ["Yemen, Rep."],
    "KGZ": ["Kyrgyz Republic"],
    "SVK": ["Slovak Republic"],
    "HKG": ["Hong Kong", "Hong Kong SAR, China", "Hong Kong SAR"],
    "MAC": ["Macao", "Macau", "Macao SAR, China"],
    "PSE": ["Palestine", "West Bank and Gaza", "State of Palestine", "Palestine, State of"],
    "VAT": ["Holy See", "Vatican City", "Holy See (Vatican City State)"],
    "NLD": ["Holland"],
    "ARE": ["UAE", "U.A.E."],
    "BHS": ["Bahamas, The"],
    "GMB": ["Gambia, The"],
    "FSM": ["Micronesia, Fed. Sts.", "Micronesia, Federated States of", "Micronesia (country)"],
    "BRN": ["Brunei Darussalam"],
    "LCA": ["St. Lucia"],
    "KNA": ["St. Kitts and Nevis"],
    "VCT": ["St. Vincent and the Grenadines"],
    "CHN": ["Chine", "Cina", "China", "PRC"],
}
# What the map says, where Natural Earth is formal.
SHORT = {
    "RUS": "Russia", "KOR": "South Korea", "PRK": "North Korea", "LAO": "Laos", "SWZ": "Eswatini",
    "COD": "DR Congo", "COG": "Congo", "GMB": "Gambia", "CZE": "Czechia",
}  # fmt: skip
CODES = {"KOS": ("XK", "XKX")}

# Natural Earth has these inside France. They have a code of their own, and statistics often count
# them apart. The box is west, south, east, north.
APART = {
    "FRA": [
        ("Réunion", (55, -22, 56, -20), ["RE", "REU", "638"], ["La Réunion", "Reunion Island", "Riunione", "Reunião"]),
        ("Guadeloupe", (-62, 15.7, -60.9, 16.6), ["GP", "GLP", "312"], ["Guadalupe", "Guadalupa"]),
        ("Martinique", (-61.3, 14.3, -60.7, 15), ["MQ", "MTQ", "474"], ["Martinica"]),
        ("French Guiana", (-55, 2, -51, 6), ["GF", "GUF", "254"],
         ["Guyane", "Guyane française", "Französisch-Guayana", "Guayana Francesa", "Guiana Francesa",
          "Guyana francese", "Guyana française", "Frans-Guyana"]),
    ]
}  # fmt: skip


def place(lon: float, lat: float) -> tuple[float, float]:
    """The Equal Earth projection, on 1000 units from side to side. The same is in world-map.tsx."""
    t = asin(sqrt(3) / 2 * sin(radians(lat)))
    a, b, c, d = 1.340264, -0.081106, 0.000893, 0.003796
    x = 2 * sqrt(3) * radians(lon) * cos(t) / (3 * (9 * d * t**8 + 7 * c * t**6 + 3 * b * t**2 + a))
    y = t * (d * t**8 + c * t**6 + b * t**2 + a)
    return 500 + x * 184.7, 245 - y * 184.7


def area(ring) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:], strict=False))) / 2


def path(ring) -> str:
    """In whole hundredths, and as steps from point to point, which keeps the file small."""
    points = [(round(x * 100), round(y * 100)) for x, y in ring]
    steps = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:], strict=False)]
    text = "".join(f"{x},{y} " for x, y in steps[:-1] if x or y)
    return f"M{points[0][0]},{points[0][1]}l{text.strip()}z"


def country(name: str, codes: list[str], names: set[str], polygons: list) -> dict:
    polygons = [[[place(*point[:2]) for point in ring] for ring in polygon] for polygon in polygons]
    sizes = [area(polygon[0]) for polygon in polygons]
    # Where the map looks for this country. Far away islands don't count.
    main_parts = [p[0] for p, size in zip(polygons, sizes, strict=True) if size >= 0.2 * max(sizes)]
    xs, ys = zip(*(point for ring in main_parts for point in ring), strict=True)
    return {
        "name": name,
        "codes": codes,
        "names": sorted(names),
        "box": [round(n, 1) for n in (min(xs), min(ys), max(xs), max(ys))],
        "path": "".join(path(ring) for polygon in polygons for ring in polygon),
    }


def main(source: str) -> None:
    made = []
    for feature in json.load(open(source))["features"]:
        about, shape = feature["properties"], feature["geometry"]
        polygons = [shape["coordinates"]] if shape["type"] == "Polygon" else shape["coordinates"]
        a3 = about["ADM0_A3"]
        for name, (west, south, east, north), its_codes, names in APART.get(a3, []):
            inside = [p for p in polygons if west < p[0][0][0] < east and south < p[0][0][1] < north]
            polygons = [p for p in polygons if p not in inside]
            made.append(country(name, its_codes, set(names), inside))
        codes = CODES.get(a3, (about["ISO_A2_EH"], about["ISO_A3_EH"])) + (about["ISO_N3_EH"],)
        names = [about[f"NAME_{language}"] for language in LANGUAGES]
        names += [about[key] for key in ("NAME", "NAME_LONG", "FORMAL_EN", "NAME_SORT", "NAME_CIAWF")]
        codes = [code for code in codes if code and code != "-99"]
        known = {name for name in names if name} | set(ALSO.get(a3, []))
        made.append(country(SHORT.get(a3, about["NAME_LONG"]), codes, known, polygons))
    # A few small islands have the code of the country they belong to. The country itself keeps it.
    largest = {}
    for one in made:
        for code in one["codes"]:
            if code not in largest or len(one["path"]) > len(largest[code]["path"]):
                largest[code] = one
    for one in made:
        one["codes"] = [code for code in one["codes"] if largest[code] is one]
    made.sort(key=lambda country: country["name"])
    target = Path(__file__).parent.parent / "src" / "world.json"
    target.write_text(json.dumps(made, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(len(made), target.stat().st_size)


main(sys.argv[1])
