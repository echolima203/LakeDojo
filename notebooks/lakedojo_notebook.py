"""Loaded in every notebook's Python: how tables look, and how SQL results come in."""

import json

TABLE = "application/vnd.lakedojo.table+json"
MAX_ROWS = 1000
MAX_COLUMNS = 200
MAX_CELL = 5000


def _kind(dtype) -> str:
    from pandas.api import types

    return "number" if types.is_numeric_dtype(dtype) and not types.is_bool_dtype(dtype) else str(dtype)


def _cell(value) -> str | None:
    import pandas

    if pandas.api.types.is_scalar(value) and pandas.isna(value):
        return None
    text = str(value)
    return text if len(text) <= MAX_CELL else text[:MAX_CELL] + "…"


def _table(frame) -> str:
    """The first rows as text, so the page can draw them like any other table."""
    import pandas

    index = frame.index
    shown = frame.iloc[:MAX_ROWS, :MAX_COLUMNS]
    if not (isinstance(index, pandas.RangeIndex) and index.name is None):
        # Keep row labels, such as the groups of a groupby, as the first columns.
        labels = shown.index.to_frame(index=False)
        labels.columns = [("" if name is None else name) for name in index.names]
        shown = pandas.concat([labels, shown.reset_index(drop=True)], axis=1)
    columns = [
        {"name": " / ".join(map(str, name)) if isinstance(name, tuple) else str(name), "type": _kind(dtype)}
        for name, dtype in zip(shown.columns, shown.dtypes, strict=True)
    ]
    values = [[_cell(value) for value in shown.iloc[:, i]] for i in range(shown.shape[1])]
    rows = [list(row) for row in zip(*values, strict=True)]
    return json.dumps(
        {"columns": columns, "rows": rows, "row_count": len(frame), "column_count": frame.shape[1]}
    )


def _plain_numbers(table):
    """Decimals, such as every sum, as the numbers that charts and pandas can work with.

    As they are, pandas would hold them as Python objects. DuckDB does the same in its .df().
    """
    import pyarrow
    from pyarrow import compute, types

    for i, field in enumerate(table.schema):
        if not types.is_decimal(field.type):
            continue
        try:
            column = table[i].cast(pyarrow.int64() if field.type.scale == 0 else pyarrow.float64())
        except pyarrow.ArrowInvalid:  # too large for a whole number
            column = compute.cast(table[i], pyarrow.float64(), safe=False)
        table = table.set_column(i, field.name, column)
    return table


def load(name: str, path: str, keep: bool = False) -> None:
    """Put a SQL result in the notebook as a DataFrame. `keep` leaves the file for Rust."""
    import os

    import pyarrow
    from IPython import get_ipython

    with pyarrow.OSFile(path) as file:
        frame = _plain_numbers(pyarrow.ipc.open_stream(file).read_all()).to_pandas()
    if not keep:
        os.unlink(path)
    get_ipython().user_ns[name] = frame


def installed(names: list[str]) -> None:
    """New packages were unpacked. Say so when Python still uses another version of one."""
    import importlib
    import importlib.metadata
    import os
    import sys

    importlib.invalidate_caches()
    folder = os.environ["LAKEDOJO_PACKAGES"]
    old = []
    for package in importlib.metadata.distributions(path=[folder]):
        if package.metadata["Name"] not in names:
            continue
        tops = {file.parts[0].removesuffix(".py") for file in package.files or [] if file.suffix == ".py"}
        files = [getattr(sys.modules.get(top), "__file__", None) for top in tops]
        if any(files):
            old.append(package.metadata["Name"])
    if old:
        print(
            f"Python already uses another version of {', '.join(sorted(old))}. To use this one, restart "
            "Python and run this cell before the others."
        )


def _pip(line: str) -> None:
    """LakeDojo handles the %pip lines at the top of a cell before Python sees them."""
    print("Put %pip install at the top of the cell, before the other code.")


class AIQueryError(Exception):
    """The message says what to do."""

    def _render_traceback_(self) -> list[str]:
        """IPython asks this. The lines of this file wouldn't help anyone."""
        return [str(self)]


def ai_query(model: str, prompt, at_most: int | None = None):
    """Asks an AI model that an admin added on the page "AI models".

    `prompt` is one text, or a pandas column or list with a text in each place. The answer has the same
    form. Every different question costs money, so many at once need `at_most`: how many you agree to.
    """
    import urllib.error
    import urllib.request

    import pandas

    one = pandas.api.types.is_scalar(prompt)
    asked = [None if pandas.isna(each) else str(each) for each in ([prompt] if one else list(prompt))]
    body = json.dumps({"model": model, "prompts": asked, "at_most": at_most}).encode()
    try:
        # LakeDojo's server answers this itself. The name exists nowhere else.
        with urllib.request.urlopen(urllib.request.Request("http://ai.lakedojo/ask", body)) as reply:
            found = json.load(reply)
    except (OSError, ValueError) as problem:
        raise AIQueryError(f"LakeDojo's server can't be reached for ai_query: {problem}") from None
    if "error" in found:
        raise AIQueryError(found["error"])
    answers = found["answers"]
    if one:
        return answers[0]
    if isinstance(prompt, pandas.Series):
        return pandas.Series(answers, index=prompt.index, name="answer", dtype=object)
    return answers


def load_ipython_extension(shell) -> None:
    import os
    import sys

    # Before the packages that come with LakeDojo, so that another version of one can be used.
    here = next((i for i, path in enumerate(sys.path) if path.endswith("site-packages")), len(sys.path))
    sys.path.insert(here, os.environ["LAKEDOJO_PACKAGES"])
    shell.register_magic_function(_pip, "line", "pip")
    shell.push({"ai_query": ai_query}, interactive=False)
    formatter = shell.display_formatter
    from IPython.core.formatters import BaseFormatter
    from traitlets import ObjectName, Unicode

    class TableFormatter(BaseFormatter):
        format_type = Unicode(TABLE)
        print_method = ObjectName("_repr_lakedojo_table_")

    tables = TableFormatter(parent=formatter)
    tables.for_type_by_name("pandas", "DataFrame", _table)
    tables.for_type_by_name("pandas", "Series", lambda series: _table(series.to_frame()))
    formatter.formatters[TABLE] = tables
    formatter.active_types = [*formatter.active_types, TABLE]
