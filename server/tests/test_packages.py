import hashlib
import io
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lakedojo import packages
from lakedojo.main import app
from lakedojo.shifu import NewQuestion

from . import test_jobs
from .test_notebooks import notebook, run

pytestmark = pytest.mark.usefixtures("python")


def wheel(name, version, needs=(), files=None):
    about = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    about += "".join(f"Requires-Dist: {one}\n" for one in needs)
    module = name.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    files = files or {f"{module}/__init__.py": f"version = {version!r}\n"}
    files |= {f"{info}/METADATA": about, f"{info}/WHEEL": "Wheel-Version: 1.0\nTag: py3-none-any\n"}
    files[f"{info}/RECORD"] = "".join(f"{file},,\n" for file in [*files, f"{info}/RECORD"])
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for file, text in files.items():
            archive.writestr(file, text)
    return f"{module}-{version}-py3-none-any.whl", data.getvalue()


@pytest.fixture
def pypi(monkeypatch):
    """Stands in for PyPI, with a few small packages."""
    made = {
        "dojo-belt": [wheel("dojo-belt", "1.0"), wheel("dojo-belt", "2.0")],
        "dojo-mat": [wheel("dojo-mat", "1.0", needs=["dojo-belt<2", "numpy"])],
        "dojo-clash": [wheel("dojo-clash", "1.0", needs=["dojo-belt>=2", "dojo-mat"])],
        "dojo-escape": [wheel("dojo-escape", "1.0", files={"../../escape.py": "x = 1\n"})],
        "dojo-source": [("dojo-source-1.0.tar.gz", b"import os")],
        "numpy": [],
    }
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            _, kind, name, *_ = self.path.split("/")
            files = made.get(name, []) if kind == "simple" else [f for all in made.values() for f in all]
            data, about = None, "text/html"
            if kind == "simple" and name in made:
                links = (
                    f'<a href="/files/{n}#sha256={hashlib.sha256(d).hexdigest()}">{n}</a>' for n, d in files
                )
                data = f"<!DOCTYPE html><html><body>{''.join(links)}</body></html>".encode()
            elif kind == "files":
                data, about = dict(files).get(name), "application/zip"
            self.send_response(200 if data is not None else 404)
            self.send_header("Content-Type", about)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            self.wfile.write(data or b"")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(packages, "PYPI", f"{address}/simple")
    monkeypatch.setattr(packages, "FILES", f"{address}/files/")
    server.made, server.asked = made, asked
    # The numpy that is here already, so that it can be chosen but not downloaded.
    import numpy

    made["numpy"].append(wheel("numpy", numpy.__version__))
    yield server
    server.shutdown()


def text(shown):
    return "".join(event.get("text", "") for event in shown)


def test_install(admin, pypi):
    book, other = notebook(admin), notebook(admin, name="Other")
    source = "# What I need\n%pip install -q dojo-mat\n\nimport dojo_belt, dojo_mat\nprint(dojo_belt.version)"
    status, shown = run(admin, book, source)
    assert status == "done", shown
    assert text(shown).splitlines() == [
        "Downloading 2 packages from PyPI",
        "Added to this notebook: dojo-mat 1.0, dojo-belt 1.0",
        "1.0",
    ]

    # It is there for later cells of this notebook, and nowhere else.
    assert (
        run(admin, book, "import numpy, dojo_mat\nprint(numpy.ones(2).sum())", cell="c1")[1][0]["text"]
        == "2.0\n"
    )
    assert "Already here: dojo-mat 1.0" in text(run(admin, book, "%pip install dojo-mat")[1])
    assert "No module named 'dojo_mat'" in text(run(admin, other, "import dojo_mat")[1])

    # Lines keep their numbers, so that an error names the right one.
    assert "line 3" in text(run(admin, book, "%pip install dojo-mat\n\n1 / 0")[1])

    # People's code can't take a new version for granted when the old one is loaded.
    status, shown = run(admin, book, "%pip install dojo-belt==2.0")
    assert status == "done" and "restart Python" in text(shown)
    admin.post(f"/api/notebooks/{book}/restart")
    status, shown = run(admin, book, "%pip install -U dojo-belt\nimport dojo_belt\nprint(dojo_belt.version)")
    assert text(shown).endswith("\n2.0\n")
    files = [
        path for path in pypi.asked if path.startswith("/files/dojo_belt-2.0") and "metadata" not in path
    ]
    assert files
    assert "No module named 'dojo_mat'" in text(run(admin, book, "import dojo_mat")[1])


@pytest.mark.parametrize(
    "line, problem",
    [
        ("install dojo-nothing", "PyPI has no package called dojo-nothing"),
        ("install dojo-source", "no ready-built dojo-source for Python"),
        ("install dojo-belt==7", "no ready-built dojo-belt==7"),
        ("install dojo-clash", "don't go together"),
        ("install dojo-escape", "a file outside its own folder"),
        ("install https://example.com/a.whl", "not the name of a package"),
        ("install git+https://example.com/a", "not the name of a package"),
        ("install 'a @ https://example.com/a.whl'", "not the name of a package"),
        ("install ./a.whl", "not the name of a package"),
        ("install --index-url https://example.com a", "can't use --index-url"),
        ("install -r requirements.txt", "can't use -r"),
        ("list", "only knows %pip install"),
        ("install", "only knows %pip install"),
    ],
)
def test_refused(admin, pypi, line, problem):
    status, shown = run(admin, notebook(admin), f"%pip {line}\nprint('went on')")
    assert status == "failed" and problem in shown[-1]["text"]


def test_not_at_the_top(admin, pypi):
    status, shown = run(admin, notebook(admin), "x = 1\n%pip install dojo-belt")
    assert "at the top of the cell" in text(shown) and not pypi.asked


def test_admin_decides(admin, person, pypi):
    assert admin.get("/api/packages/settings").json() == {"allow": "all", "listed": []}
    reply = admin.put(
        "/api/packages/settings", json={"allow": "listed", "listed": ["Dojo_Mat", " dojo.mat "]}
    )
    assert reply.json() == {"allow": "listed", "listed": ["dojo-mat"]}
    editor = person("Ed", "editor")
    assert editor.put("/api/packages/settings", json={"allow": "all"}).status_code == 403
    book = notebook(editor)
    assert "on the page “Packages and web”" in text(run(editor, book, "%pip install dojo-belt")[1])
    # What an allowed package needs comes with it.
    assert run(editor, book, "%pip install dojo-mat")[0] == "done"
    user = editor.get("/api/me").json()
    around = app.state.answers._around(user, NewQuestion(question="Go"), [])
    assert "only allows these packages for %pip install: dojo-mat" in around
    admin.put("/api/packages/settings", json={"allow": "none"})
    assert "turned off" in text(run(editor, book, "%pip install dojo-mat")[1])


def test_changed_download(admin, pypi):
    name, data = pypi.made["dojo-belt"][1]
    pypi.made["dojo-belt"] = [(name, data)]
    real = packages.choose

    def wrong(*given):
        return [one.model_copy(update={"sha256": "0" * 64}) for one in real(*given)]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(packages, "choose", wrong)
        status, shown = run(admin, notebook(admin), "%pip install dojo-belt")
    assert status == "failed" and "did not arrive as PyPI described it" in shown[-1]["text"]


def test_a_job_gets_the_same_packages(admin, pypi):
    book = notebook(
        admin,
        {"type": "python", "source": "%pip install dojo-mat"},
        {"type": "python", "source": "import dojo_mat\nprint(dojo_mat.version)"},
    )
    done = test_jobs.run(admin, test_jobs.job(admin, book))
    assert done["status"] == "done", done
    # The person's own Python for this notebook doesn't have them.
    assert "No module named" in text(run(admin, book, "import dojo_mat")[1])
