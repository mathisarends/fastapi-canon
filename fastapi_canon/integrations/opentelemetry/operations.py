from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from contextvars import ContextVar
from typing import TYPE_CHECKING

from fastapi_canon.integration import OperationTracing

if TYPE_CHECKING:
    from opentelemetry.trace import TracerProvider


excluded: ContextVar[bool] = ContextVar("canon.telemetry.excluded", default=False)


def operation_spans(provider: TracerProvider | None) -> OperationTracing:
    from opentelemetry import trace
    from opentelemetry.context import Context
    from opentelemetry.instrumentation.utils import is_instrumentation_enabled
    from opentelemetry.trace import StatusCode

    tracer = trace.get_tracer("fastapi_canon", tracer_provider=provider)

    def start(
        kind: str, name: str | None, parent: object | None
    ) -> Callable[[str], None] | None:
        if excluded.get() or not is_instrumentation_enabled():
            return None
        attributes = {"canon.operation.kind": kind}
        if name is not None:
            attributes["canon.operation.name"] = name
        title = f"{kind} {name}" if name is not None else kind
        stack = ExitStack()
        current = trace.get_current_span()
        native = getattr(current, "attributes", None) or {}
        if (
            kind.startswith("mcp.")
            and native.get("fastmcp.span.seam")
            and (provider is None or provider is trace.get_tracer_provider())
        ):
            span = current
            span.set_attributes(attributes)
        else:
            context = Context() if kind == "job" else None
            if isinstance(parent, trace.Span):
                context = trace.set_span_in_context(parent)
            span = stack.enter_context(
                tracer.start_as_current_span(
                    title,
                    attributes=attributes,
                    context=context,
                    record_exception=False,
                    set_status_on_exception=False,
                )
            )

        def finish(outcome: str) -> None:
            try:
                span.set_attribute("canon.operation.outcome", outcome)
                if outcome == "error":
                    span.set_status(StatusCode.ERROR)
            finally:
                stack.close()

        return finish

    return OperationTracing(start)
