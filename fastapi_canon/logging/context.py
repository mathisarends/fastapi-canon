from collections.abc import Generator
from contextlib import contextmanager


@contextmanager
def log_context(**fields: object) -> Generator[None]:
    from structlog.contextvars import (  # noqa: PLC0415 -- AccessLog uses no structured context
        bind_contextvars,
        clear_contextvars,
        get_contextvars,
    )

    previous = get_contextvars()
    clear_contextvars()
    bind_contextvars(**fields)
    try:
        yield
    finally:
        clear_contextvars()
        bind_contextvars(**previous)
