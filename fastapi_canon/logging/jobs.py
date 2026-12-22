from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from uuid import uuid4

type _Isolate = Callable[..., AbstractContextManager[None]]

_active: _Isolate | None = None


@contextmanager
def activated_job_logging(isolate: _Isolate) -> Iterator[None]:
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
