"""Tries a notebook cell that Shifu wrote, before the person sees it.

Smaller models often write a cell that can't work. Here they hear why, while they are still
answering. Nothing runs: a query is only prepared, and Python is only read.
"""

import ast
import builtins
import re
import sys

from .lake import LakeError
from .packages import split
from .statement import understand
from .views import attach

# What comes with the notebooks image and people may import. See notebooks/requirements.in.
INSTALLED = {
    "IPython", "PIL", "dateutil", "duckdb", "joblib", "matplotlib", "mpl_toolkits", "narwhals", "numpy",
    "packaging", "pandas", "plotly", "psutil", "pyarrow", "pylab", "pyparsing", "requests", "scipy",
    "seaborn", "six", "sklearn",
}  # fmt: skip
GIVEN = {"ai_query", "display", "get_ipython", "In", "Out", "exit", "quit", "__name__", "__file__", "__doc__"}


def chart_problem(chart: dict, columns: list[dict]) -> str | None:
    """Why this chart can't be drawn from these columns. The app chooses columns in chart-data.ts."""
    names = [column["name"] for column in columns]
    numbers = [column["name"] for column in columns if column["type"].endswith("number")]
    texts = [name for name in names if name not in numbers]
    has = "The columns are: " + ", ".join(f"{c['name']} ({c['type']})" for c in columns) + "."
    used = [chart["x"], chart["split"], chart["lat"], chart["lon"], *chart["y"]]
    if unknown := [name for name in used if name and name not in names]:
        return f"The chart uses {', '.join(unknown)}, which the query doesn't give. {has}"
    if wrong := [name for name in (*chart["y"], chart["lat"], chart["lon"]) if name and name not in numbers]:
        return f"The chart needs a number, and {', '.join(wrong)} is none. {has}"
    match chart["type"]:
        case "map":
            points = chart["lat"] and chart["lon"]
            named = {name.lower() for name in numbers}
            points = points or (named & {"lat", "latitude"} and named & {"lon", "lng", "long", "longitude"})
            if not points and (chart["x"] in numbers or not texts):
                return f"A map needs a column with countries, or lat and lon. {has}"
        case "combo" if len(set(chart["y"]) or set(numbers)) < 2:
            return f"Bars and a line need two columns with numbers. For one number, use bar. {has}"
        case "scatter" if len(numbers) < 2:
            return f"This chart needs two columns with numbers. {has}"
        case "heatmap" if len(names) < 3 or not numbers:
            return f"A heatmap needs two columns to group by, and a number. {has}"
        case _ if not numbers:
            return f"This chart needs a column with numbers. {has}"
    return None


def sql_problem(
    state, user: dict, source: str, chart: dict | None, known: set[tuple[str, str]], others: list[str]
) -> str | None:
    """`known` are the tables that Shifu may use, and `others` the other SQL cells, which can make more."""
    try:
        statement = understand(source)
        if statement.kind != "select":
            return "Only a SELECT has a chart." if chart else None
        if statement.params:
            return "A notebook has no parameters such as $city. Write the value in the SQL."
        for schema, table in sorted(statement.reads - known):
            made = re.compile(rf"\b(create|into)\b[^;]*\b{re.escape(schema)}\W+{re.escape(table)}\b", re.I)
            if not any(made.search(other) for other in others):
                return f"{schema}.{table} is not among the tables you can use."
            return None  # It is only there after that cell has run.
        if statement.outside or statement.remote:
            return None  # Asking the other database can cost money.
        attach(state, user, statement)
        columns = state.runner.columns(statement)
    except LakeError as problem:
        return str(problem)
    return chart_problem(chart, columns) if chart else None


def python_problem(
    source: str, others: list[str], results: list[str], can_install: bool = True
) -> str | None:
    """`others` are the other Python cells, and `results` the names of the SQL results."""
    lines, code = split(source)
    try:
        tree = ast.parse(_without_magic(code))
    except (SyntaxError, ValueError, RecursionError, MemoryError) as problem:
        where = f" on line {problem.lineno}" if isinstance(problem, SyntaxError) and problem.lineno else ""
        return f"This is not valid Python{where}: {getattr(problem, 'msg', None) or problem}."
    trees, installs = [tree], bool(lines)
    for other in others:
        more, code_there = split(other)
        installs = installs or bool(more)
        try:
            trees.append(ast.parse(_without_magic(code_there)))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return None  # What that cell makes can't be known.

    # The name of a package can differ from what it is imported as, so any %pip line is enough.
    imported = {name.split(".")[0] for name in _imports(tree)}
    missing = sorted(imported - INSTALLED - sys.stdlib_module_names)
    if missing and not installs:
        return f"{', '.join(missing)} is not installed. " + (
            "Start this cell with a line %pip install and the name of the package. That works here."
            if can_install
            else "No packages can be added here, so do it with what there is."
        )

    made = {name for one in trees for name in _made(one)}
    if "*" in made:
        return None
    unknown = sorted(_used(tree) - made - set(results) - GIVEN - set(dir(builtins)))
    if unknown:
        have = f"The SQL cells give: {', '.join(results)}." if results else "No SQL cell gives a result yet."
        return f"No cell makes {', '.join(unknown)}. {have}"
    return None


def _without_magic(code: str) -> str:
    return "\n".join(
        re.match(r"\s*", line)[0] + "pass" if line.lstrip().startswith(("%", "!")) else line
        for line in code.split("\n")
    )


def _imports(tree: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
    return found


def _made(tree: ast.AST) -> set[str]:
    """Every name that gets a value anywhere, also inside a function: a miss is better than a false alarm."""
    found = set()
    for node in ast.walk(tree):
        match node:
            case ast.Name(id=name, ctx=ast.Store() | ast.Del()) | ast.arg(arg=name):
                found.add(name)
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
                found.add(name)
            case ast.Import(names=names) | ast.ImportFrom(names=names):
                found |= {name.asname or name.name.split(".")[0] for name in names}
            case (
                ast.ExceptHandler(name=str(name))
                | ast.MatchAs(name=str(name))
                | ast.MatchStar(name=str(name))
            ):
                found.add(name)
            case ast.MatchMapping(rest=str(name)) | ast.TypeVar(name=name):
                found.add(name)
    return found


def _used(tree: ast.AST) -> set[str]:
    return {
        node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
