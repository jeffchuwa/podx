"""The Job model, its log buffer, and the serial worker thread.

Jobs run one at a time (a single worker thread reading a queue.Queue) because
translating and summarising are heavy.
"""

from __future__ import annotations

import itertools
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from . import PodxError
from . import actions
from . import llm, watch

MAX_LOG_LINES = 2000
MAX_JOBS_KEPT = 50

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"

VALID_ACTIONS = ("export", "summarize", "translate")


@dataclass
class Output:
    kind: str  # transcript | summary | translation
    path: str
    name: str

    def to_dict(self) -> dict:
        return {"kind": self.kind, "path": self.path, "name": self.name}


@dataclass
class Job:
    id: str
    input: str
    actions: list[str]
    summary_lang: str | None = None  # None: the language saved in Settings
    summary_style: str = "detailed"
    summary_model: str = llm.DEFAULT_SUMMARIZE_MODEL
    translate_to: str = "en"
    translate_model: str = llm.DEFAULT_TRANSLATE_MODEL
    wait: int = watch.DEFAULT_WAIT

    status: str = STATUS_QUEUED
    episode: dict | None = None
    log: list[str] = field(default_factory=list)
    outputs: list[Output] = field(default_factory=list)
    error: str | None = None
    waiting_seconds_left: int | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _seq: itertools.count = field(default_factory=itertools.count, repr=False)

    # -- Change notifications, consumed by SSE -----------------------------

    listeners: list[queue.Queue] = field(default_factory=list, repr=False)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            backlog = list(self.log)
            status = self.status
            self.listeners.append(q)
        for line in backlog:
            q.put(("log", line))
        q.put(("status", status))
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self.listeners:
                self.listeners.remove(q)

    def _emit(self, kind: str, payload: str) -> None:
        for q in list(self.listeners):
            try:
                q.put_nowait((kind, payload))
            except Exception:  # pragma: no cover - drop it if the queue is full
                pass

    # -- Writes ------------------------------------------------------------

    def append_log(self, message: str) -> None:
        for line in str(message).splitlines() or [""]:
            with self._lock:
                self.log.append(line)
                if len(self.log) > MAX_LOG_LINES:
                    del self.log[: len(self.log) - MAX_LOG_LINES]
            self._emit("log", line)

    def set_status(self, status: str) -> None:
        with self._lock:
            self.status = status
        self._emit("status", status)

    def set_episode(self, episode) -> None:
        data = {
            "track_id": episode.track_id,
            "title": episode.title,
            "show": episode.show_title,
            "author": episode.author or episode.show_author,
            "published": episode.pub_date.strftime("%Y-%m-%d") if episode.pub_date else None,
            "link": episode.url,
        }
        with self._lock:
            self.episode = data
        self._emit("status", self.status)

    def set_waiting(self, remaining) -> None:
        """Countdown callback from watch: seconds remaining, or None when not waiting."""
        value = None if remaining is None else max(0, int(remaining))
        with self._lock:
            if self.waiting_seconds_left == value:
                return
            self.waiting_seconds_left = value
        self._emit("status", self.status)

    def add_output(self, kind: str, path) -> None:
        from pathlib import Path

        p = Path(path)
        with self._lock:
            self.outputs.append(Output(kind=kind, path=str(p), name=p.name))
        self._emit("status", self.status)

    # -- Reads ---------------------------------------------------------------

    def summary_dict(self) -> dict:
        with self._lock:
            return {
                "id": self.id,
                "status": self.status,
                "input": self.input,
                "actions": list(self.actions),
                "episode": dict(self.episode) if self.episode else None,
                "error": self.error,
                "waiting_seconds_left": self.waiting_seconds_left,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "outputs": [o.to_dict() for o in self.outputs],
            }

    def to_dict(self) -> dict:
        data = self.summary_dict()
        with self._lock:
            data["log"] = list(self.log)
        return data


# --------------------------------------------------------------------------
# The function that does the work. Tests swap in a fake.
# --------------------------------------------------------------------------

def execute(job: Job) -> None:
    """Run the requested actions in order, logging progress into the job."""
    wanted = [a for a in VALID_ACTIONS if a in job.actions]
    actions.run_pipeline(
        job.input,
        summarize="summarize" in wanted,
        translate="translate" in wanted,
        force_export="export" in wanted,
        summary_lang=job.summary_lang,
        summary_style=job.summary_style,
        summary_model=job.summary_model,
        translate_to=job.translate_to,
        translate_model=job.translate_model,
        wait=job.wait,
        log=job.append_log,
        on_episode=job.set_episode,
        on_output=job.add_output,
        on_tick=job.set_waiting,
    )


# --------------------------------------------------------------------------
# The queue
# --------------------------------------------------------------------------

class JobQueue:
    """A serial job queue: one background worker runs jobs in submission order."""

    def __init__(self, runner: Callable[[Job], None] = execute):
        self.runner = runner
        self._queue: queue.Queue[Job | None] = queue.Queue()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._work, name="podx-worker", daemon=True)
        self._thread.start()

    # -- Submit and query --------------------------------------------------

    def submit(self, **kwargs) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], **kwargs)
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
            while len(self._order) > MAX_JOBS_KEPT:
                self._jobs.pop(self._order.pop(0), None)
        self._queue.put(job)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def recent(self, limit: int = MAX_JOBS_KEPT) -> list[Job]:
        with self._lock:
            ids = list(reversed(self._order))[:limit]
            return [self._jobs[i] for i in ids if i in self._jobs]

    # -- Worker thread -----------------------------------------------------

    def _work(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            job.started_at = time.time()
            job.set_status(STATUS_RUNNING)
            try:
                self.runner(job)
                job.set_waiting(None)
                job.finished_at = time.time()
                job.set_status(STATUS_DONE)
            except PodxError as exc:
                job.set_waiting(None)
                job.error = exc.message
                job.append_log(f"Error: {exc.message}")
                job.finished_at = time.time()
                job.set_status(STATUS_ERROR)
            except Exception as exc:  # noqa: BLE001
                job.set_waiting(None)
                job.error = f"The job failed: {exc}"
                job.append_log(f"Error: {exc}")
                job.finished_at = time.time()
                job.set_status(STATUS_ERROR)
            finally:
                self._queue.task_done()

    def stop(self) -> None:
        self._queue.put(None)
