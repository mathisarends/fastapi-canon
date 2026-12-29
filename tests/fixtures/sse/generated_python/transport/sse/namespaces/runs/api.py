from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from pydantic import TypeAdapter

from tests.fixtures.sse.generated_python.transport import contracts as Models
from tests.fixtures.sse.generated_python.transport.sse.runtime import (
    Event,
    RequestOptions,
    Transport,
    append_query,
    validate_parameter,
)


class RunsApi:
    _runs_end_event_adapter: TypeAdapter[Models.DoneEvent] = TypeAdapter(
        Models.DoneEvent
    )
    _runs_end_problem_adapters: dict[str, TypeAdapter[Any]] = {}
    _runs_end_http_problem_adapters: dict[str, TypeAdapter[Any]] = {
        "urn:fastapi-canon:problem/internal_error": TypeAdapter(
            Models.InternalServerProblem
        ),
    }
    _runs_events_fail_adapter = TypeAdapter(bool)
    _runs_events_event_adapter: TypeAdapter[Models.RunUpdate] = TypeAdapter(
        Models.RunUpdate
    )
    _runs_events_problem_adapters: dict[str, TypeAdapter[Any]] = {}
    _runs_events_http_problem_adapters: dict[str, TypeAdapter[Any]] = {
        "urn:fastapi-canon:problem/validation_error": TypeAdapter(
            Models.RequestValidationProblem
        ),
        "urn:fastapi-canon:problem/internal_error": TypeAdapter(
            Models.InternalServerProblem
        ),
    }

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def end(
        self,
        *,
        options: RequestOptions | None = None,
    ) -> AsyncGenerator[Event[Models.DoneEvent], None]:
        """
        End

        HTTP GET /end.

        Opens the HTTP request when iteration begins. Parameter and body preparation may fail at the method call.

        After a 401, a configured credential renewal can repeat the request once, before the stream opens. The SDK never reconnects or replays events after that.

        HTTP failures raise HttpError; reading or decoding failures raise TransportError or EventStreamParseError. Application error events remain events.

        Declared HTTP response bodies: RunsEndErrorBody (500 application/problem+json). HttpError.details may also contain undeclared JSON, text, or no body; validate it before accessing application fields.

        Path, query and header parameters and JSON bodies are validated with Pydantic at the method call, before serialization or HTTP I/O. Optional None parameters are omitted. Pydantic's normal type coercion applies; invalid arguments raise ValidationError.

        Use contextlib.aclosing for deterministic cleanup when exiting iteration early. Task cancellation closes the response and propagates normally.

        Events are validated with Pydantic against generated shapes, variants and supported scalar constraints (string pattern/length, numeric bounds/multiples). Unsupported source constraints are diagnosed during generation; this is not full JSON Schema validation.

        Unknown event variants fail by default. For a top-level discriminated union, RequestOptions(unknown_events='ignore') skips unknown string tags. Malformed known events, missing tags and invalid JSON still fail.

        EventStreamParseError exposes operation_id, category (invalid_json or invalid_event_schema), and validation_errors without input values. Its data and chained cause may contain sensitive content; the SDK does not log them automatically.
        """
        _query: list[tuple[str, str]] = []
        _headers: dict[str, str] = {}
        return self._transport.stream(
            "/end",
            "GET",
            self._runs_end_event_adapter,
            operation_id="runs.end",
            canon_stream=True,
            decode=lambda data, event, event_id: Event(
                data=data, event=event, id=event_id
            ),
            problem_adapters=self._runs_end_problem_adapters,
            http_problem_adapters=self._runs_end_http_problem_adapters,
            query=_query,
            headers=_headers,
            options=options,
        )

    def events(
        self,
        *,
        fail: bool | None = None,
        options: RequestOptions | None = None,
    ) -> AsyncGenerator[Event[Models.RunUpdate], None]:
        """
        Events

        HTTP GET /updates.

        Opens the HTTP request when iteration begins. Parameter and body preparation may fail at the method call.

        After a 401, a configured credential renewal can repeat the request once, before the stream opens. The SDK never reconnects or replays events after that.

        HTTP failures raise HttpError; reading or decoding failures raise TransportError or EventStreamParseError. Application error events remain events.

        Declared HTTP response bodies: RunsEventsErrorBody (422 application/problem+json; 500 application/problem+json). HttpError.details may also contain undeclared JSON, text, or no body; validate it before accessing application fields.

        Path, query and header parameters and JSON bodies are validated with Pydantic at the method call, before serialization or HTTP I/O. Optional None parameters are omitted. Pydantic's normal type coercion applies; invalid arguments raise ValidationError.

        Use contextlib.aclosing for deterministic cleanup when exiting iteration early. Task cancellation closes the response and propagates normally.

        Events are validated with Pydantic against generated shapes, variants and supported scalar constraints (string pattern/length, numeric bounds/multiples). Unsupported source constraints are diagnosed during generation; this is not full JSON Schema validation.

        Unknown event variants fail by default. For a top-level discriminated union, RequestOptions(unknown_events='ignore') skips unknown string tags. Malformed known events, missing tags and invalid JSON still fail.

        EventStreamParseError exposes operation_id, category (invalid_json or invalid_event_schema), and validation_errors without input values. Its data and chained cause may contain sensitive content; the SDK does not log them automatically.
        """
        if fail is not None:
            fail = validate_parameter(self._runs_events_fail_adapter, fail)
        _query: list[tuple[str, str]] = []
        _headers: dict[str, str] = {}
        append_query(_query, "fail", fail, explode=True)
        return self._transport.stream(
            "/updates",
            "GET",
            self._runs_events_event_adapter,
            operation_id="runs.events",
            canon_stream=True,
            decode=lambda data, event, event_id: Event(
                data=data, event=event, id=event_id
            ),
            problem_adapters=self._runs_events_problem_adapters,
            http_problem_adapters=self._runs_events_http_problem_adapters,
            query=_query,
            headers=_headers,
            options=options,
        )
