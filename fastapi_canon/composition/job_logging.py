import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from uuid import uuid4

logger = logging.getLogger(__name__)

type LogFields[T] = Callable[[T], Mapping[str, object]]


@dataclass(frozen=True, slots=True, kw_only=True)
class JobLogging:
    isolate: Callable[..., AbstractContextManager[None]]
    bind: Callable[..., object]


_active: JobLogging | None = None


@contextmanager
def activated_job_logging(jobs: JobLogging) -> Iterator[None]:
    global _active
    _active = jobs
    try:
        yield
    finally:
        _active = None


def job_context(name: str) -> AbstractContextManager[None]:
    if _active is None:
        return nullcontext()
    return _active.isolate(job_name=name, job_id=uuid4().hex)


def bind_job_fields[T](item: T, log_fields: LogFields[T], *, handler: str) -> None:
    if _active is None:
        return
    try:
        _active.bind(**log_fields(item))
    except Exception:
        logger.exception("Log fields for %s failed", handler)
