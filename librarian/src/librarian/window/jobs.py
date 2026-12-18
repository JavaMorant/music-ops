"""One small in-process job runner (ruling G5).

A job has an id, a kind, a state, progress (done, total, a label), a result and
a plain error sentence. One heavy job runs at a time. Cancel is cooperative: the
job checks between files. Once a job says it has started changing things
(``point_of_no_return``), it can no longer be cancelled and says so. A job
belongs to the server, not the tab: a reopened page asks for the current job
and carries on showing it.
"""

from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
FINISHED = (DONE, FAILED, CANCELLED)
KEEP_FINISHED = 20

CANNOT_CANCEL = ("This change is already being applied and cannot be stopped now. "
                 "It will finish by itself; you can undo it afterwards on the Runs page.")


class JobBusy(Exception):
    """Another heavy job is running."""


class Cancelled(Exception):
    """Raised inside a job at a cancel point once cancel was asked for."""


@dataclass
class Job:
    id: str
    kind: str
    title: str
    heavy: bool = True
    state: str = QUEUED
    done: int = 0
    total: int = 0
    label: str = ""
    result: object = None
    error: str | None = None
    cancel_asked: bool = False
    cancellable: bool = True
    started: float = field(default_factory=time.time)
    finished: float | None = None

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "title": self.title, "state": self.state,
                "progress": {"done": self.done, "total": self.total, "label": self.label},
                "result": self.result, "error": self.error, "cancel_asked": self.cancel_asked,
                "cancellable": self.cancellable and self.state not in FINISHED,
                "started": self.started, "finished": self.finished}


class JobHandle:
    """What a running job sees: progress, cancel points, the point of no return."""

    def __init__(self, job: Job, lock: threading.Lock) -> None:
        self._job, self._lock = job, lock

    def progress(self, done: int, total: int, label: str = "") -> None:
        with self._lock:
            self._job.done, self._job.total, self._job.label = done, total, label

    def check_cancel(self) -> None:
        """A cancel point: call it between files."""
        if self._job.cancel_asked and self._job.cancellable:
            raise Cancelled()

    def point_of_no_return(self) -> None:
        """From here on the job changes things and cannot be cancelled."""
        self.check_cancel()
        with self._lock:
            self._job.cancellable = False


class JobRunner:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._threads: dict[str, threading.Thread] = {}

    def start(self, kind: str, title: str, fn: Callable[[JobHandle], object], *,
              heavy: bool = True) -> Job:
        """Start ``fn(handle)`` in a thread. Refuses a second heavy job (JobBusy)."""
        with self._lock:
            if heavy:
                busy = next((j for j in self._jobs.values() if j.heavy and j.state not in FINISHED), None)
                if busy is not None:
                    raise JobBusy(f"Wait for \"{busy.title}\" to finish (or cancel it) before starting "
                                  "another one.")
            job = Job(id=uuid4().hex[:12], kind=kind, title=title, heavy=heavy)
            self._jobs[job.id] = job
            self._order.append(job.id)
            self._trim()
        handle = JobHandle(job, self._lock)

        def run() -> None:
            job.state = RUNNING
            try:
                job.result = fn(handle)
                job.state = DONE
            except Cancelled:
                job.state = CANCELLED
                job.label = "Cancelled. Nothing more was done."
            except Exception as exc:
                job.state = FAILED
                job.error = str(exc) or type(exc).__name__
                job.label = "Stopped by a problem."
                traceback.print_exc()
            finally:
                job.finished = time.time()

        t = threading.Thread(target=run, name=f"librarian-job-{job.id}", daemon=True)
        self._threads[job.id] = t
        t.start()
        return job

    def _trim(self) -> None:
        finished = [i for i in self._order if self._jobs[i].state in FINISHED]
        while len(finished) > KEEP_FINISHED:
            old = finished.pop(0)
            self._order.remove(old)
            self._jobs.pop(old, None)
            self._threads.pop(old, None)

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        return [self._jobs[i] for i in reversed(self._order) if i in self._jobs]

    def current(self) -> Job | None:
        """The job running now, else the newest one (a reopened page re-attaches)."""
        jobs = self.list()
        running = next((j for j in jobs if j.state not in FINISHED), None)
        return running or (jobs[0] if jobs else None)

    def cancel(self, job_id: str) -> tuple[bool, str]:
        job = self._jobs.get(job_id)
        if job is None:
            return False, "That job is not known (the app may have restarted)."
        if job.state in FINISHED:
            return False, "That job has already finished."
        if not job.cancellable:
            return False, CANNOT_CANCEL
        job.cancel_asked = True
        return True, "Stopping after the current file."

    def wait(self, job_id: str, timeout: float = 10.0) -> Job | None:
        t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)
        return self._jobs.get(job_id)

    def busy(self) -> bool:
        return any(j.heavy and j.state not in FINISHED for j in self._jobs.values())
