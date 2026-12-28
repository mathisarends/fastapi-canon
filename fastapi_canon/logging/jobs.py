import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from time import perf_counter
from uuid import uuid4

type _Isolate = Callable[..., AbstractContextManager[None]]

_active: _Isolate | None = None


@contextmanager
def correlated_jobs(isolate: _Isolate) -> Iterator[None]:
    global _active
    _active = isolate
    try:
        yield
    finally:
        _active = None


def job_context(name: str) -> AbstractContextManager[None]:
    if _active is None:
        return nullcontext()
    return _active(job_name=name, job_id=uuid4().hex)


@contextmanager
def execution() -> Iterator[None]:
    if _active is None:
        yield
        return
    started = perf_counter()
    outcome = "cancelled"
    try:
        yield
    except Exception:
        outcome = "error"
        raise
    else:
        outcome = "ok"
    finally:
        event = {
            "ok": "job.completed",
            "error": "job.failed",
            "cancelled": "job.cancelled",
        }
        logging.getLogger("fastapi_canon.operations").log(
            logging.ERROR if outcome == "error" else logging.INFO,
            event[outcome],
            extra={
                "outcome": outcome,
                "duration_ms": round((perf_counter() - started) * 1000, 2),
            },
        )
