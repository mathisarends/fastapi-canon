import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from time import perf_counter
from uuid import uuid4

type _Isolate = Callable[..., AbstractContextManager[None]]
type StartObserver = Callable[[], Callable[[str], None] | None]

JOB_LOGGER = "fastapi_canon.operations.jobs"
_active: _Isolate | None = None


@contextmanager
def correlated_jobs(isolate: _Isolate) -> Iterator[None]:
    global _active
    _active = isolate
    try:
        yield
    finally:
        _active = None


class JobRun:
    def __init__(self) -> None:
        self._started: float | None = None
        self.on_start: StartObserver | None = None
        self._on_finish: Callable[[str], None] | None = None

    def start(self) -> None:
        if self.on_start is not None:
            self._on_finish = self.on_start()
        if _active is not None:
            self._started = perf_counter()

    def finish(self, outcome: str) -> bool:
        on_finish, self._on_finish = self._on_finish, None
        try:
            return self._record(outcome)
        finally:
            if on_finish is not None:
                on_finish(outcome)

    def _record(self, outcome: str) -> bool:
        if self._started is None:
            return False
        duration_ms = round((perf_counter() - self._started) * 1000, 2)
        self._started = None
        event = {
            "ok": "job.completed",
            "error": "job.failed",
            "cancelled": "job.cancelled",
        }
        logging.getLogger(JOB_LOGGER).log(
            logging.ERROR if outcome == "error" else logging.INFO,
            event[outcome],
            exc_info=outcome == "error",
            extra={"outcome": outcome, "duration_ms": duration_ms},
        )

        return True


@contextmanager
def job_context(name: str) -> Iterator[JobRun]:
    context = (
        nullcontext() if _active is None else _active(job_name=name, job_id=uuid4().hex)
    )
    run = JobRun()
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
