"""Work that goes on in the background while a page follows it, such as a notebook cell."""

import asyncio
import contextlib
import json
import threading
import time
import uuid
from collections.abc import Callable

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

KEEP_FINISHED_SECONDS = 60


class LiveRun:
    def __init__(self, user: dict) -> None:
        self.id = uuid.uuid4()
        self.user = user
        self.events: list[dict] = []
        self.finished_at: float | None = None
        self.stop_asked = False

    def end(self, status: str, seconds: float) -> None:
        self.events.append({"type": "end", "status": status, "seconds": seconds})
        self.finished_at = time.monotonic()


class LiveRuns[Run: LiveRun]:
    def __init__(self) -> None:
        self._runs: dict[uuid.UUID, Run] = {}
        self._lock = threading.Lock()

    def active(self, user_id: int) -> list[Run]:
        return [r for r in list(self._runs.values()) if r.user["id"] == user_id and r.finished_at is None]

    def close(self) -> None:
        """Stops everything."""
        for run in list(self._runs.values()):
            if run.finished_at is None:
                with contextlib.suppress(Exception):
                    self.stop(run)

    def stop(self, run: Run) -> None:
        raise NotImplementedError

    def find(self, run_id: uuid.UUID, user_id: int) -> Run:
        run = self._runs.get(run_id)
        if not run or run.user["id"] != user_id:
            raise HTTPException(404, "This run has ended.")
        return run

    def launch(
        self, run: Run, work: Callable[[Run], None], clashes: Callable[[Run], bool], refusal: str
    ) -> None:
        """Starts the work, unless a run of the same person that clashes with it is active."""
        with self._lock:
            if any(clashes(other) for other in self.active(run.user["id"])):
                raise HTTPException(409, refusal)
            old = time.monotonic() - KEEP_FINISHED_SECONDS
            self._runs = {i: r for i, r in self._runs.items() if r.finished_at is None or r.finished_at > old}
            self._runs[run.id] = run
        threading.Thread(target=work, args=[run], daemon=True).start()


def stream(run: LiveRun) -> StreamingResponse:
    """One line of JSON per event, from the start of the run until its end."""

    async def lines():
        sent = 0
        while True:
            events = run.events[sent:]
            for event in events:
                yield json.dumps(event) + "\n"
            sent += len(events)
            if events and events[-1]["type"] == "end":
                return
            await asyncio.sleep(0.1)

    return StreamingResponse(lines(), media_type="application/x-ndjson")


def settled(events: list[dict]) -> list[dict]:
    """What stays on the page once the run has ended."""
    kept: list[dict] = []
    for event in events:
        if event["type"] == "clear":
            kept = []
        elif event["type"] == "text" and kept and kept[-1]["type"] == "text":
            kept[-1] = {"type": "text", "text": kept[-1]["text"] + event["text"]}
        elif event["type"] != "started":
            # Postgres can't store this character.
            kept.append({k: v.replace("\x00", "") if isinstance(v, str) else v for k, v in event.items()})
    return kept
