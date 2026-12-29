"""Ends what runs for someone whose rights became smaller.

A query, a cell, an answer of Shifu or a job takes the person's rights when it starts. Without this it
would go on with them after the person was removed from a workspace, made a viewer, or switched off.
It ends all that runs for them, also in their other workspaces: that is rare, and simpler to be sure of.
"""

import contextlib
import logging
import threading

from .python_cells import PythonUnavailable

log = logging.getLogger("lakedojo")
# The change is saved when the request that made it ends. What starts before that still has the old rights.
AFTER_SECONDS = 1.0


def end_work(state, user_id: int) -> None:
    try:
        for job in list(state.jobs._runs.values()):
            if job.owner["id"] == user_id:
                threading.Thread(target=state.jobs.stop, args=[job.id], daemon=True).start()
        for answer in state.answers.active(user_id):
            state.answers.stop(answer)
        for cell in state.cell_runs.active(user_id):
            with contextlib.suppress(PythonUnavailable):
                state.cell_runs.stop(cell)
        state.runner.stop_all_of(user_id)
        tickets = state.apps.tickets
        for name in [name for name, one in list(tickets.known.items()) if one.user["id"] == user_id]:
            tickets.known.pop(name, None)
        # Their Python would keep the tables that it read in its memory.
        with contextlib.suppress(PythonUnavailable):
            for one in state.python.overview().get("running", []):
                if one["user"] == user_id:
                    state.python.stop(one["user"], one["notebook"])
    except Exception:
        log.exception("Could not end what runs for someone whose rights changed")


def end_work_soon(state, user_id: int) -> None:
    timer = threading.Timer(AFTER_SECONDS, end_work, [state, user_id])
    timer.daemon = True
    timer.start()
