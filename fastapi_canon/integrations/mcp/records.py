import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import perf_counter

from fastapi_canon.diagnostics import McpKind

from .tool_errors import DeclaredMcpError


@contextmanager
def record_operation(
    request_id: str | None,
    kind: McpKind,
    operation: str | None,
    *,
    end_span: Callable[[str], None] | None = None,
) -> Iterator[None]:
    if request_id is None and end_span is None:
        yield
        return
    started = perf_counter()
    fields: dict[str, object] = {"operation": operation, "request_id": request_id}
    outcome = "cancelled"
    try:
        yield
    except Exception as error:
        outcome = "error"
        if isinstance(error, DeclaredMcpError):
            fields["problem_code"] = error.error.code
        raise
    else:
        outcome = "ok"
    finally:
        try:
            if request_id is not None:
                fields["outcome"] = outcome
                fields["duration_ms"] = round((perf_counter() - started) * 1000, 2)
                logging.getLogger("fastapi_canon.operations").log(
                    logging.WARNING if outcome == "error" else logging.INFO,
                    "mcp.%s.completed",
                    kind,
                    extra=fields,
                )
        finally:
            if end_span is not None:
                end_span(outcome)
