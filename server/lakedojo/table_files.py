"""Files that can become a table: CSV, Excel, Parquet and JSON.

DuckDB reads most of them itself. A sheet of a workbook is first turned into Parquet, after a look
at all of its cells, because Excel has a type for each cell and not for each column.
"""

import contextlib
import uuid
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, time
from pathlib import Path
from typing import Literal

import pyarrow as pa
import pyarrow.parquet as pq
from python_calamine import CalamineError, CalamineWorkbook, PasswordError, ZipError

from .lake import LakeError, text

Kind = Literal["csv", "excel", "parquet", "json"]

EXCEL_BYTES = 100_000_000
UNPACKED_BYTES = 2_000_000_000
# A workbook has to fit in memory. A larger table is better off as CSV or Parquet.
MAX_CELLS = 5_000_000


def kind_of(path: Path, name: str) -> Kind:
    """Looks at the start of the file first, because its name can be wrong."""
    with path.open("rb") as file:
        start = file.read(8)
    if start.startswith(b"PAR1"):
        return "parquet"
    # New and old workbooks. OpenDocument sheets are like the new ones.
    if start.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        return "excel"
    return "json" if name.lower().endswith((".json", ".jsonl", ".ndjson")) else "csv"


def sheets_of(path: Path) -> list[str]:
    with _workbook(path) as book:
        return book.sheet_names


@contextlib.contextmanager
def relation(path: Path, kind: Kind, sheet: str | None = None) -> Iterator[tuple[str, str]]:
    """The function and its first argument that read the file in SQL."""
    if kind != "excel":
        yield {"csv": "read_csv", "parquet": "read_parquet", "json": "read_json"}[kind], text(str(path))
        return
    converted = path.with_name(f"{path.name}-{uuid.uuid4().hex}")
    try:
        pq.write_table(read_sheet(path, sheet), converted)
        yield "read_parquet", text(str(converted))
    finally:
        converted.unlink(missing_ok=True)


@contextlib.contextmanager
def _workbook(path: Path) -> Iterator[CalamineWorkbook]:
    if path.stat().st_size > EXCEL_BYTES:
        raise LakeError("This workbook is too large. Save the sheet as a CSV file and upload that.")
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as packed:
                if sum(part.file_size for part in packed.infolist()) > UNPACKED_BYTES:
                    raise LakeError(
                        "This workbook is too large. Save the sheet as a CSV file and upload that."
                    )
        with CalamineWorkbook.from_path(path) as book:
            yield book
    except PasswordError:
        raise LakeError("This workbook has a password. Save a copy without one and upload that.") from None
    except (CalamineError, ZipError, zipfile.BadZipFile, OSError):
        raise LakeError("This file can't be read. Is it an Excel workbook?") from None


def read_sheet(path: Path, sheet: str | None) -> pa.Table:
    with _workbook(path) as book:
        if not book.sheet_names or (sheet is not None and sheet not in book.sheet_names):
            raise LakeError("This sheet is not in the workbook.")
        found = book.get_sheet_by_name(sheet or book.sheet_names[0])
        if found.total_height * found.total_width > MAX_CELLS:
            raise LakeError("This sheet is too large. Save it as a CSV file and upload that.")
        # Rows and columns without anything, such as those around the table, don't count.
        rows = [row for row in found.to_python() if any(cell != "" for cell in row)]
    if len(rows) < 2:
        raise LakeError("This sheet needs a row with the column names, and rows under it.")
    header, *rows = rows
    used = [
        i for i in range(len(header)) if header[i] != "" or any(row[i] != "" for row in rows)
    ]  # fmt: skip
    names, arrays = [], []
    for i in used:
        name = " ".join(_as_text(header[i]).split())[:200] or f"column_{i + 1}"
        number, unique = 2, name
        while unique.lower() in {n.lower() for n in names}:
            unique, number = f"{name}_{number}", number + 1
        names.append(unique)
        arrays.append(_column([None if row[i] == "" else row[i] for row in rows]))
    return pa.Table.from_arrays(arrays, names=names)


def _column(cells: list) -> pa.Array:
    kinds = {type(cell) for cell in cells if cell is not None}
    if kinds == {bool}:
        return pa.array(cells, pa.bool_())
    if kinds and kinds <= {int, float}:
        if all(cell is None or (float(cell).is_integer() and abs(cell) < 2**53) for cell in cells):
            return pa.array([None if cell is None else int(cell) for cell in cells], pa.int64())
        return pa.array([None if cell is None else float(cell) for cell in cells], pa.float64())
    if kinds and kinds <= {date, datetime}:
        times = [
            datetime(cell.year, cell.month, cell.day) if type(cell) is date else cell for cell in cells
        ]  # fmt: skip
        if all(moment is None or moment.time() == time() for moment in times):
            return pa.array([moment and moment.date() for moment in times], pa.date32())
        return pa.array(times, pa.timestamp("us"))
    return pa.array([None if cell is None else _as_text(cell) for cell in cells], pa.string())


def _as_text(cell) -> str:
    if isinstance(cell, bool):
        return "true" if cell else "false"
    if isinstance(cell, float) and cell.is_integer() and abs(cell) < 2**53:
        return str(int(cell))
    return str(cell)
