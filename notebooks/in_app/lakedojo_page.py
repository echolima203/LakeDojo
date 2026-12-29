"""Runs an app: python lakedojo_page.py FOLDER SOCKET streamlit|page

With Streamlit, app.py is the page. Without it, app.py has a FastAPI app called "app", and all
other files are given to the browser, index.html first, except Python files and
requirements.txt. Then an app can also be only a page, without an app.py.
"""

import importlib
import os
import sys
import traceback
from pathlib import Path

import uvicorn

OPTIONS = {
    "SERVER_HEADLESS": "true",
    "SERVER_FILE_WATCHER_TYPE": "none",
    "BROWSER_GATHER_USAGE_STATS": "false",
    # LakeDojo has checked who asks, and gives no cookies to apps.
    "SERVER_ENABLE_CORS": "false",
    "SERVER_ENABLE_XSRF_PROTECTION": "false",
    "SERVER_MAX_UPLOAD_SIZE": "25",
    "CLIENT_TOOLBAR_MODE": "viewer",
    "CLIENT_SHOW_ERROR_LINKS": "false",
}


MAPS = "/_lakedojo/maps/"
"""Plotly gets the shapes of the countries here, and not from the internet. See the Dockerfile."""


def with_streamlit(folder: Path):
    os.environ |= {f"STREAMLIT_{name}": value for name, value in OPTIONS.items()}
    from starlette.responses import FileResponse
    from streamlit.starlette import App

    app = App(folder / "app.py")
    shapes = FileResponse(Path(__file__).with_name("maps.json"), headers={"Cache-Control": "max-age=86400"})

    async def with_maps(scope, receive, send):
        is_map = scope["type"] == "http" and scope["path"].startswith(MAPS)
        await (shapes if is_map else app)(scope, receive, send)

    return with_maps


def with_page(folder: Path):
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse

    app = FastAPI()
    if (folder / "app.py").exists():
        try:
            app = getattr(importlib.import_module("app"), "app", None)
        except Exception as problem:
            # Only what happened in the files of the app itself.
            place = problem.__traceback__
            while place and not place.tb_frame.f_code.co_filename.startswith(f"{folder}/"):
                place = place.tb_next
            traceback.print_exception(problem.with_traceback(place))
            sys.exit(1)
        if not hasattr(app, "add_api_route"):
            sys.exit("app.py needs a FastAPI app with the name app: app = FastAPI()")

    def page(name: str = "index.html"):
        file = folder / (name or "index.html")
        if "/" in name or not file.is_file() or file.suffix == ".py" or name == "requirements.txt":
            raise HTTPException(404, "There is nothing at this address of the app.")
        return FileResponse(file, headers={"Cache-Control": "no-cache"})

    # Last, so that the addresses in app.py come first.
    app.add_api_route("/{name:path}", page, methods=["GET"], include_in_schema=False)
    return app


def main() -> None:
    folder, door = Path(sys.argv[1]), sys.argv[2]
    sys.path[0] = str(folder)  # instead of the folder of this file, which is in PYTHONPATH too
    app = with_streamlit(folder) if sys.argv[3] == "streamlit" else with_page(folder)
    uvicorn.run(
        app, uds=door, access_log=False, log_level="warning", server_header=False, proxy_headers=False
    )


main()
