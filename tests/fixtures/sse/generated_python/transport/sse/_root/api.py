from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from pydantic import TypeAdapter

from tests.fixtures.sse.generated_python.transport import contracts as Models
from tests.fixtures.sse.generated_python.transport.sse.runtime import (
    RequestOptions,
    Transport,
    append_query,
    encode_path,
    set_header,
    validate_parameter,
)


class Api:
    _nested_events_x_trace_adapter = TypeAdapter(Models.NestedEventsXTrace)
    _nested_events_item_id_adapter = TypeAdapter(int)
    _nested_events_labels_adapter = TypeAdapter(Models.NestedEventsLabels)
    _nested_events_event_adapter: TypeAdapter[Models.FixtureEvent] = TypeAdapter(
        Models.FixtureEvent
    )
    _nested_events_problem_adapters: dict[str, TypeAdapter[Any]] = {}
    _nested_events_http_problem_adapters: dict[str, TypeAdapter[Any]] = {
        "urn:fastapi-canon:problem/validation_error": TypeAdapter(
            Models.RequestValidationProblem
        ),
        "urn:fastapi-canon:problem/internal_error": TypeAdapter(
            Models.InternalServerProblem
        ),
    }

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def nested_events(
        self,
        *,
        x_trace: Models.NestedEventsXTrace | None = None,
        item_id: int,
        labels: Models.NestedEventsLabels | None = None,
        options: RequestOptions | None = None,
    ) -> AsyncGenerator[Models.FixtureEvent, None]:
        """
        Nested Events

        HTTP GET /nested/{item_id}.

        Opens the HTTP request when iteration begins. Parameter and body preparation may fail at the method call.

        After a 401, a configured credential renewal can repeat the request once, before the stream opens. The SDK never reconnects or replays events after that.

        HTTP failures raise HttpError; reading or decoding failures raise TransportError or EventStreamParseError. Application error events remain events.

        Declared HTTP response bodies: NestedEventsErrorBody (422 application/problem+json; 500 application/problem+json). HttpError.details may also contain undeclared JSON, text, or no body; validate it before accessing application fields.

        Path, query and header parameters and JSON bodies are validated with Pydantic at the method call, before serialization or HTTP I/O. Optional None parameters are omitted. Pydantic's normal type coercion applies; invalid arguments raise ValidationError.

        Use contextlib.aclosing for deterministic cleanup when exiting iteration early. Task cancellation closes the response and propagates normally.

        Events are validated with Pydantic against generated shapes, variants and supported scalar constraints (string pattern/length, numeric bounds/multiples). Unsupported source constraints are diagnosed during generation; this is not full JSON Schema validation.

        Unknown event variants fail by default. For a top-level discriminated union, RequestOptions(unknown_events='ignore') skips unknown string tags. Malformed known events, missing tags and invalid JSON still fail.

        EventStreamParseError exposes operation_id, category (invalid_json or invalid_event_schema), and validation_errors without input values. Its data and chained cause may contain sensitive content; the SDK does not log them automatically.
        """
        if x_trace is not None:
            x_trace = validate_parameter(self._nested_events_x_trace_adapter, x_trace)
        item_id = validate_parameter(self._nested_events_item_id_adapter, item_id)
        if labels is not None:
            labels = validate_parameter(self._nested_events_labels_adapter, labels)
        _query: list[tuple[str, str]] = []
        _headers: dict[str, str] = {}
        set_header(_headers, "x-trace", x_trace)
        append_query(_query, "labels", labels, explode=True)
        return self._transport.stream(
            "/nested/" + encode_path(item_id) + "",
            "GET",
            self._nested_events_event_adapter,
            operation_id="nested_events",
            canon_stream=False,
            decode=lambda data, _event, _event_id: data,
            problem_adapters=self._nested_events_problem_adapters,
            http_problem_adapters=self._nested_events_http_problem_adapters,
            query=_query,
            headers=_headers,
            options=options,
        )
