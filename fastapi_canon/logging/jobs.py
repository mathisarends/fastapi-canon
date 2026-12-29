import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from time import perf_counter
from uuid import uuid4

from .config import JobLogging

type _Isolate = Callable[..., AbstractContextManager[None]]

JOB_LOGGER = "fastapi_canon.operations.jobs"
_active: tuple[_Isolate, JobLogging] | None = None


@contextmanager
def correlated_jobs(isolate: _Isolate, options: JobLogging) -> Iterator[None]:
    global _active
    _active = (isolate, options)
    try:
        yield
    finally:
        _active = None


class JobRun:
    def __init__(self, handler: object) -> None:
        self._options: JobLogging | None = None
        self._handler = handler
        self._started: float | None = None

    def start(self) -> None:
        if _active is not None:
            self._options = _active[1]
            self._started = perf_counter()

    def finish(self, outcome: str) -> bool:
        if self._started is None:
            return False
        assert self._options is not None
        duration_ms = (perf_counter() - self._started) * 1000
        self._started = None
        threshold = self._options.slow_ms
        slow = threshold is not None and duration_ms >= threshold
        if (
            outcome == "ok"
            and not slow
            and any(
                handler is self._handler for handler in self._options.exclude_success
            )
        ):
            return True
        event = {
            "ok": "job.completed",
            "error": "job.failed",
            "cancelled": "job.cancelled",
        }
        level = logging.WARNING if slow and outcome == "ok" else logging.INFO
        if outcome == "error":
            level = logging.ERROR
        logging.getLogger(JOB_LOGGER).log(
            level,
            event[outcome],
            exc_info=outcome == "error",
            extra={"outcome": outcome, "duration_ms": round(duration_ms, 2)},
        )

        return True


@contextmanager
def job_context(name: str, handler: object) -> Iterator[JobRun]:
    active = _active
    context = (
        nullcontext()
        if active is None
        else active[0](job_name=name, job_id=uuid4().hex)
    )
    run = JobRun(handler)
    with context:
        outcome = "cancelled"
        try:
            yield run
        except Exception:
            outcome = "error"
            raise
        else:
            outcome = "ok"
        finally:
            run.finish(outcome)
