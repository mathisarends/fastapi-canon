def trace_fields() -> dict[str, str]:
    try:
        from opentelemetry import trace  # noqa: PLC0415 -- load logging parts only when used
    except ImportError:
        return {}
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {
        "trace_id": f"{context.trace_id:032x}",
        "span_id": f"{context.span_id:016x}",
    }
