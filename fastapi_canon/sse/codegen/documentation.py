from fastapi_canon.codegen import ClientLanguage, schema_name

from .ir import Operation


def operation_doc(operation: Operation, language: ClientLanguage) -> str:
    paragraphs = [part for part in (operation.summary, operation.description) if part]
    paragraphs.extend(
        [
            f"HTTP {operation.method} {operation.path}.",
            "Opens the HTTP request when iteration begins. "
            "Parameter and body preparation may fail at the method call.",
            f"{_credential_retry(operation.method, language)} "
            "The SDK never reconnects or replays events after that.",
            "HTTP failures raise HttpError; reading or decoding failures raise "
            "TransportError or EventStreamParseError. Application error events "
            "remain events.",
        ]
    )
    if operation.errors:
        name = schema_name(operation.operation_id) + "ErrorBody"
        response_types = {
            f"{error.status} {error.media_type}" for error in operation.errors
        }
        responses = "; ".join(sorted(response_types))
        paragraphs.append(
            f"Declared HTTP response bodies: {name} ({responses}). "
            "HttpError.details may also contain undeclared JSON, text, or no body; "
            "validate it before accessing application fields."
        )
    if language == "typescript":
        paragraphs.extend(
            [
                "Breaking iteration closes the reader and aborts the request. "
                "Caller cancellation propagates the AbortSignal reason.",
                "Events are JSON-decoded with static types; their schemas "
                "are not validated at runtime.",
            ]
        )
    else:
        paragraphs.extend(
            [
                "Path, query and header parameters and JSON bodies are validated "
                "with Pydantic at the method call, before serialization or HTTP I/O. "
                "Optional None parameters are omitted. Pydantic's normal type "
                "coercion applies; invalid arguments raise ValidationError.",
                "Use contextlib.aclosing for deterministic cleanup when exiting "
                "iteration early. Task cancellation closes the response and "
                "propagates normally.",
                "Events are validated with Pydantic against generated shapes, "
                "variants and supported scalar constraints (string pattern/length, "
                "numeric bounds/multiples). Unsupported source constraints are "
                "diagnosed during generation; this is not full JSON Schema validation.",
                "Unknown event variants fail by default. For a top-level discriminated "
                "union, RequestOptions(unknown_events='ignore') skips unknown string "
                "tags. Malformed known events, missing tags and invalid JSON "
                "still fail.",
                "EventStreamParseError exposes operation_id, category (invalid_json or "
                "invalid_event_schema), and validation_errors without input values. "
                "Its data and chained cause may contain sensitive content; the "
                "SDK does not log them automatically.",
            ]
        )
    if operation.deprecated:
        paragraphs.append(
            "@deprecated" if language == "typescript" else "Deprecated endpoint."
        )
    text = "\n\n".join(paragraphs)
    if language == "typescript":
        return text.replace("*/", "*\\/")
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\x00", "\\x00")


def _credential_retry(method: str, language: ClientLanguage) -> str:
    if method in ("GET", "HEAD"):
        return (
            "After a 401, a configured credential renewal can repeat the request once, "
            "before the stream opens."
        )
    if language == "typescript":
        return (
            "After a 401, a configured credential renewal can repeat the request once, "
            "before the stream opens, if allowWriteRetry returns true."
        )
    return "After a 401, the request is not repeated."
