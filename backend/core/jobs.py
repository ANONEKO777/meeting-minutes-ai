"""Background work, and the events a client follows it by.

`JobBook` owns every job. The ones that load a model run one at a time on one worker, holding
`model_gate`; live captions hold the same gate, so a meeting waits as queued until they stop. A
meeting has at most one unfinished job. A job's story is its `EventLog`, which a late subscriber
replays from the start. Nothing here knows about HTTP.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum

from backend.core.errors import AppError
from backend.core.files import os_failure
from backend.core.ports import Cancelled

log = logging.getLogger(__name__)

KEEPALIVE_S = 15.0
_GATE_POLL_S = 0.1


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def finished(self) -> bool:
        return self in (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED)


@dataclass(frozen=True, slots=True)
class JobEvent:
    seq: int
    kind: str
    data: Mapping[str, object]
    last: bool


class EventLog:
    """Events in order. `append` is called from any thread, `follow` from the event loop."""

    def __init__(self) -> None:
        self._events: list[JobEvent] = []
        self._lock = threading.Lock()
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def append(self, kind: str, data: Mapping[str, object], *, last: bool = False) -> None:
        """`last` ends the stream of every follower after this event."""
        with self._lock:
            self._events.append(JobEvent(len(self._events), kind, data, last))
            for loop, wake in self._waiters:
                loop.call_soon_threadsafe(wake.set)

    async def follow(self, after: int = -1) -> AsyncIterator[JobEvent | None]:
        """Every event with `seq > after`, then new ones, ending after the last event. Yields None
        every `KEEPALIVE_S` seconds of silence."""
        wake = asyncio.Event()
        entry = (asyncio.get_running_loop(), wake)
        with self._lock:
            self._waiters.append(entry)
        try:
            while True:
                wake.clear()
                with self._lock:
                    pending = self._events[after + 1 :]
                for event in pending:
                    yield event
                    after = event.seq
                    if event.last:
                        return
                if pending:
                    continue
                try:
                    await asyncio.wait_for(wake.wait(), KEEPALIVE_S)
                except TimeoutError:
                    yield None
        finally:
            with self._lock:
                self._waiters.remove(entry)


Settle = Callable[[JobStatus, str | None], None]
"""Told how the job ended, and why when it failed."""


class Job:
    def __init__(self, meeting_id: str | None, settle: Settle | None) -> None:
        self.id = uuid.uuid4().hex
        self.meeting_id = meeting_id
        self.log = EventLog()
        self.cancel = threading.Event()
        self._settle = settle
        self._lock = threading.Lock()
        self._status = JobStatus.QUEUED
        self._step: str | None = None
        self._overall = 0.0
        self.log.append("status", {"status": JobStatus.QUEUED})

    @property
    def status(self) -> JobStatus:
        with self._lock:
            return self._status

    @property
    def finished(self) -> bool:
        return self.status.finished

    def describe(self) -> dict[str, object]:
        with self._lock:
            return {
                "id": self.id,
                "status": self._status.value,
                "step": self._step,
                "overall": self._overall,
            }

    def start(self) -> bool:
        """False when the job was cancelled while it waited."""
        with self._lock:
            if self._status is not JobStatus.QUEUED:
                return False
            self._status = JobStatus.RUNNING
            self.log.append("status", {"status": JobStatus.RUNNING})
            return True

    def progress(self, step: str, fraction: float, overall: float) -> None:
        """Overall progress never goes back. A report that changes nothing a person sees is
        dropped, because every event is kept for replay."""
        with self._lock:
            fraction, overall = round(fraction, 3), max(self._overall, round(overall, 3))
            if self._status is not JobStatus.RUNNING:
                return
            if step == self._step and overall == self._overall and fraction not in (0.0, 1.0):
                return
            self._step, self._overall = step, overall
            self.log.append("progress", {"step": step, "fraction": fraction, "overall": overall})

    def request_cancel(self) -> None:
        """A job that waits ends at once, a running one after its child process is stopped."""
        with self._lock:
            self.cancel.set()
            if self._status is JobStatus.QUEUED:
                self._finish(JobStatus.CANCELLED, {})

    def finish(self, status: JobStatus, data: Mapping[str, object]) -> None:
        with self._lock:
            if not self._status.finished:
                self._finish(status, data)

    def fail(self, exc: AppError) -> None:
        error = {"error": {"code": exc.code, "message": exc.message}}
        with self._lock:
            if not self._status.finished:
                self._finish(JobStatus.FAILED, error, exc.message)

    def _finish(
        self, status: JobStatus, data: Mapping[str, object], problem: str | None = None
    ) -> None:
        """The meeting settles before the last event, so a client that reads it on that event
        sees the end state."""
        if self._settle is not None:
            try:
                self._settle(status, problem)
            except (AppError, OSError):
                log.exception("job %s ended but its meeting could not be updated", self.id)
        self._status = status
        if status is JobStatus.DONE:
            self._overall = 1.0
        self.log.append(status.value, {**data, "overall": self._overall}, last=True)


Work = Callable[[Job], Mapping[str, object]]
"""Does the job and gives what its `done` event says."""


class JobBook:
    def __init__(self) -> None:
        self.model_gate = threading.Lock()
        """Held by whoever has a model loaded. Live captions take it without waiting, and refuse
        to start when they cannot."""
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._models = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-job")
        self._others = ThreadPoolExecutor(max_workers=2, thread_name_prefix="job")

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise AppError("job_not_found", "找不到這項工作。", status=404)
        return job

    def active(self, meeting_id: str) -> Job | None:
        with self._lock:
            return self._active(meeting_id)

    def _active(self, meeting_id: str) -> Job | None:
        return next(
            (
                job
                for job in self._jobs.values()
                if job.meeting_id == meeting_id and not job.status.finished
            ),
            None,
        )

    def submit(
        self,
        work: Work,
        *,
        meeting_id: str | None = None,
        uses_model: bool = True,
        admit: Callable[[], None] | None = None,
        settle: Settle | None = None,
    ) -> Job:
        """Queue `work`. `admit` runs once the meeting is known to have no other job, and may
        raise to refuse. `settle` runs exactly once, however the job ends."""
        job = Job(meeting_id, settle)
        with self._lock:
            if meeting_id is not None and self._active(meeting_id) is not None:
                raise AppError("meeting_busy", "這場會議正在處理中。", status=409)
            if admit is not None:
                admit()
            self._jobs[job.id] = job
        if uses_model:
            self._models.submit(self._with_gate, job, work)
        else:
            self._others.submit(_run, job, work)
        return job

    def _with_gate(self, job: Job, work: Work) -> None:
        while not self.model_gate.acquire(timeout=_GATE_POLL_S):
            if job.cancel.is_set():
                return
        try:
            _run(job, work)
        finally:
            self.model_gate.release()

    def shutdown(self) -> None:
        """Cancel everything and wait for the running jobs to stop their child processes."""
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            job.request_cancel()
        for pool in (self._models, self._others):
            pool.shutdown(wait=True, cancel_futures=True)


def _run(job: Job, work: Work) -> None:
    if not job.start():
        return
    try:
        result = work(job)
    except Cancelled:
        job.finish(JobStatus.CANCELLED, {})
    except AppError as exc:
        job.fail(exc)
    except OSError as exc:
        log.exception("job %s failed", job.id)
        job.fail(os_failure(exc))
    except Exception:
        log.exception("job %s crashed", job.id)
        job.fail(AppError("internal_error", "處理時發生未預期的錯誤，請再試一次。"))
    else:
        job.finish(JobStatus.DONE, result)
