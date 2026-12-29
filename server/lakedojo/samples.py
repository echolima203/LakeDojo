"""Free public data that people can add with one click, to try LakeDojo.

Each file is a fixed version that is checked after the download, so it always has the same
columns. The licenses were read in December 2026. Keep "credit" with the data.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

import httpx2
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .api import User
from .catalog import ADDING, Identifier, NewSchema, create_schema, find_schema, save_note
from .git_folders import Waiting
from .lake import LakeError
from .views import find_view
from .who_changed import noted

router = APIRouter(prefix="/api/samples")

HOME = "samples"
"""The schema that is made for them when it isn't there yet."""
RAW = "https://raw.githubusercontent.com/"
MAX_BYTES = 50_000_000


@dataclass
class Sample:
    title: str
    about: str
    rows: int
    megabytes: float
    source: str
    source_url: str
    license: str
    url: str
    sha256: str
    select: str
    """Reads from "file"."""
    example: str
    """A first query. {table} is the table."""
    na: str = ""
    """What the file has for a missing value."""


SAMPLES = {
    "co2": Sample(
        title="CO₂ emissions by country",
        about="Emissions per year since 1750, in million tonnes, with coal, oil, gas and cement apart.",
        rows=56269,
        megabytes=15.2,
        source="Our World in Data, from the Global Carbon Project",
        source_url="https://github.com/owid/co2-data",
        license="CC BY 4.0",
        url=RAW + "owid/co2-data/7c2082bcb5a4d340aa8b32a3374c68743848e2b0/owid-co2-data.csv",
        sha256="300fb68fe6b0d514ed7f5cf773df77d7e24a495438d84b76e2f39eba1584a0f7",
        select="""SELECT country, iso_code, year, population, co2, co2_per_capita,
                         coal_co2, oil_co2, gas_co2, cement_co2 FROM file""",
        example="""SELECT country, co2, co2_per_capita
FROM {table}
WHERE year = 2020 AND iso_code IS NOT NULL
ORDER BY co2 DESC
LIMIT 10""",
    ),
    "airports": Sample(
        title="Airports of the world",
        about="Name, type, place and codes of every airport, from the largest ones to small airfields.",
        rows=86614,
        megabytes=12.8,
        source="OurAirports",
        source_url="https://ourairports.com/data/",
        license="Public domain",
        url=RAW + "davidmegginson/ourairports-data/7cf29349e536fcd4dc270ae90e8472df23cbf703/airports.csv",
        sha256="115a32cefaf35dbd15b2820aa994e779c154f19272b15593c627f783ffaac8d3",
        select="""SELECT ident, type, name, municipality AS city, iso_country AS country, continent,
                         latitude_deg AS latitude, longitude_deg AS longitude, elevation_ft,
                         scheduled_service, iata_code, icao_code FROM file""",
        example="""SELECT country, count(*) AS airports
FROM {table}
WHERE type = 'large_airport'
GROUP BY country
ORDER BY airports DESC
LIMIT 10""",
    ),
    "weather": Sample(
        title="Weather in Seattle",
        about="Rain, temperature and wind for each day from 2012 to 2015.",
        rows=1461,
        megabytes=0.05,
        source="NOAA, prepared by Vega Datasets",
        source_url="https://github.com/vega/vega-datasets",
        license="Public domain",
        url=RAW + "vega/vega-datasets/d6242eb1a61366ad9a1ff8ad6b7a50680bf3d171/data/seattle-weather.csv",
        sha256="0845078a290b48e3149ab8639966824110a251db4e06fc144c06ebb534af23be",
        select="SELECT date AS day, precipitation, temp_max, temp_min, wind, weather FROM file",
        example="""SELECT date_trunc('month', day)::DATE AS month, round(avg(temp_max), 1) AS average_high,
       sum(precipitation) AS rain
FROM {table}
GROUP BY month
ORDER BY month""",
    ),
    "penguins": Sample(
        title="Penguins",
        about="Size and weight of penguins of three species, measured on islands near Palmer Station.",
        rows=344,
        megabytes=0.02,
        source="palmerpenguins, by Horst, Hill and Gorman",
        source_url="https://github.com/allisonhorst/palmerpenguins",
        license="CC0",
        url=RAW
        + "allisonhorst/palmerpenguins/8957207b78d6ccd1b4654a9dd9c9041b657478ab/inst/extdata/penguins.csv",
        sha256="f204db2c753b0937caac3cb35258562c14f073e4bbc76be24b4c51ce22767a93",
        select="SELECT * FROM file",
        example="""SELECT species, count(*) AS penguins, round(avg(body_mass_g)) AS average_weight
FROM {table}
GROUP BY species
ORDER BY average_weight DESC""",
        na="NA",
    ),
}


@router.get("")
def list_samples(user: User):
    shown = ("title", "about", "rows", "megabytes", "source", "source_url", "license", "example")
    return [{"id": key, **{name: getattr(one, name) for name in shown}} for key, one in SAMPLES.items()]


class Place(BaseModel):
    schema_name: Identifier = HOME


@router.post("/{sample_id}", status_code=201)
def add_sample(sample_id: str, place: Place, user: Waiting, request: Request):
    state, sample = request.app.state, SAMPLES.get(sample_id)
    if not sample:
        raise HTTPException(404, "There is no sample with this name.")
    name = place.schema_name
    with state.pool.connection() as db:
        exists = db.execute("SELECT FROM schemas WHERE name = %s", [name]).fetchone()
        if name == HOME and exists is None:
            create_schema(
                NewSchema(name=HOME, description="Free public data to try things"), user, db, state.lake
            )
        find_schema(db, user, name, "write")
        has_view = find_view(db, name, sample_id) is not None
    if has_view or sample_id in state.lake.tables(name):
        raise HTTPException(409, f"There is already a table called {sample_id} in this schema.")
    path = state.uploads.new_path()
    try:
        download(sample, path)
        with state.pool.connection() as db:
            schema = find_schema(db, user, name, "write", ADDING)
            with noted(state, user, name, sample_id, "sample"):
                rows = state.lake.table_from_sample(path, name, sample_id, sample.select, sample.na)
            credit = (
                f"{sample.about} Source: {sample.source} ({sample.source_url}). License: {sample.license}."
            )
            save_note(db, schema["id"], sample_id, credit)
    except LakeError as problem:
        raise HTTPException(422, str(problem)) from problem
    finally:
        path.unlink(missing_ok=True)
    return {"schema": name, "name": sample_id, "row_count": rows}


def download(sample: Sample, path: Path) -> None:
    found, size = hashlib.sha256(), 0
    try:
        with (
            path.open("wb") as out,
            httpx2.stream("GET", sample.url, timeout=20, follow_redirects=True) as reply,
        ):
            reply.raise_for_status()
            for chunk in reply.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    break
                found.update(chunk)
                out.write(chunk)
    except httpx2.HTTPError as problem:
        raise HTTPException(
            502, "Can't download this now. Check that LakeDojo can reach GitHub."
        ) from problem
    if found.hexdigest() != sample.sha256:
        raise HTTPException(502, "The file is not the one that was expected, so it was not used.")
