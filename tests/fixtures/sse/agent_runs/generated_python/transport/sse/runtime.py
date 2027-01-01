from __future__ import annotations

import asyncio
import codecs
import re
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, aclosing
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from functools import cache
from typing import Any, Literal, cast
from uuid import UUID

import httpx
from pydantic import JsonValue, TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from tests.fixtures.sse.agent_runs.generated_python.transport.problem import (
    HttpError,
    ProblemError,
    ProtocolError,
    TransportError,
    parse_problem,
    problem_uri,
)
from tests.fixtures.sse.agent_runs.generated_python.transport.registry import PROBLEMS

_JSON_ADAPTER = TypeAdapter[JsonValue](JsonValue)
_LINE_END = re.compile(r"\r\n|\r|\n")
DEFAULT_TIMEOUT = httpx.Timeout(None, connect=10.0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Event[T]:
    data: T
    event: str | None = None
    id: str | None = None


class EventStreamError(ProtocolError):
    code = "event_stream_error"


class EventStreamParseError(EventStreamError):
    """Invalid event data. Raw data and chained exceptions may contain secrets."""

    def __init__(
        self,
        data: str,
        *,
        operation_id: str | None = None,
        category: Literal["invalid_json", "invalid_event_schema"] | None = None,
        validation_errors: list[ErrorDetails] | None = None,
    ) -> None:
        self.data = data
        self.operation_id = operation_id
        self.category = category
        self.validation_errors = validation_errors or []
        super().__init__(
            "Invalid JSON or event schema in SSE data", code="event_stream_parse_error"
        )


class _Default(Enum):
    TIMEOUT = "inherit"


@dataclass(frozen=True)
class RequestOptions:
    headers: Mapping[str, str] | None = None
    timeout_seconds: float | _Default | None = _Default.TIMEOUT
    unknown_events: Literal["error", "ignore"] = "error"


type ParameterValue = str | int | float | bool | UUID | datetime | None


def validate_parameter[T](adapter: TypeAdapter[T], value: T) -> T:
    """Validate/coerce inputs while preserving valid numeric wire representations."""
    return _preserve_numbers(value, adapter.validate_python(value))


def encode_path(value: ParameterValue) -> str:
    from urllib.parse import quote

    text = scalar(value)
    if text in {".", ".."}:
        raise ValueError("Path parameters cannot be dot segments")
    return quote(text, safe="")


def scalar(value: ParameterValue) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def append_query(
    query: list[tuple[str, str]],
    name: str,
    value: ParameterValue | Sequence[ParameterValue],
    *,
    explode: bool,
    required: bool = False,
) -> None:
    if value is None:
        if required:
            raise TypeError(f"Required query parameter {name} cannot be None")
        return
    if not isinstance(value, str | int | float | bool | UUID | datetime):
        if explode:
            query.extend((name, scalar(item)) for item in value)
        else:
            query.append((name, ",".join(scalar(item) for item in value)))
    else:
        query.append((name, scalar(value)))


def set_header(
    headers: dict[str, str], name: str, value: ParameterValue, *, required: bool = False
) -> None:
    if value is None:
        if required:
            raise TypeError(f"Required header parameter {name} cannot be None")
        return
    headers[name] = scalar(value)


async def iter_sse(response: httpx.Response) -> AsyncGenerator[str, None]:
    async for frame in _iter_frames(response):
        yield frame.data


async def _iter_frames(
    response: httpx.Response, *, strict: bool = False
) -> AsyncGenerator[Event[str], None]:
    decoder = codecs.getincrementaldecoder("utf-8-sig")("strict")
    # Fragments of the current unterminated line, joined once it ends.
    pending: list[str] = []
    data: list[str] = []
    skip_lf = False
    event: str | None = None
    event_id: str | None = None

    def accept_line(current: str) -> Event[str] | None:
        nonlocal data, event, event_id
        if not current:
            frame = (
                Event(data="\n".join(data), event=event, id=event_id) if data else None
            )
            data, event, event_id = [], None, None
            return frame
        field, _, value = current.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            data.append(value)
        elif field == "event":
            event = value
        elif field == "id" and "\x00" not in value:
            event_id = value
        return None

    async for chunk in response.aiter_bytes():
        text = decoder.decode(chunk)
        if skip_lf and text:
            skip_lf = False
            if text[0] == "\n":
                text = text[1:]
        if not text:
            continue
        lines = _LINE_END.split(text)
        if len(lines) == 1:
            pending.append(text)
            continue
        # A trailing CR may be the first half of a CRLF split across chunks.
        skip_lf = text[-1] == "\r"
        if pending:
            pending.append(lines[0])
            lines[0] = "".join(pending)
            pending.clear()
        if rest := lines.pop():
            pending.append(rest)
        for line in lines:
            payload = accept_line(line)
            if payload is not None:
                yield payload
    # A strict stream drops its unfinished frame, which may end inside a character.
    if strict:
        return
    pending.append(decoder.decode(b"", final=True))
    if line := "".join(pending):
        accept_line(line)
    if data:
        yield Event(data="\n".join(data), event=event, id=event_id)


type OpenStream = Callable[..., AbstractAsyncContextManager[httpx.Response]]


class Transport:
    def __init__(
        self,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        open_stream: OpenStream | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = httpx.Headers(headers)
        # Streams may idle indefinitely, but an unreachable host should fail fast.
        self.http_client = http_client or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
        self.owns_client = http_client is None
        self.open_stream = open_stream or self.http_client.stream

    async def aclose(self) -> None:
        if self.owns_client:
            await self.http_client.aclose()

    async def stream[T, Result](
        self,
        path: str,
        method: str,
        adapter: TypeAdapter[T],
        *,
        decode: Callable[[T, str | None, str | None], Result],
        operation_id: str | None = None,
        canon_stream: bool = False,
        resume: bool | str = False,
        problem_adapters: Mapping[str, TypeAdapter[Any]] | None = None,
        http_problem_adapters: Mapping[str, TypeAdapter[Any]] | None = None,
        query: list[tuple[str, str]],
        headers: Mapping[str, str],
        body: bytes | None = None,
        options: RequestOptions | None = None,
    ) -> AsyncGenerator[Result, None]:
        discriminator: str | None = None
        known_tags: frozenset[str] = frozenset()
        if options and options.unknown_events not in {"error", "ignore"}:
            raise ValueError("unknown_events must be 'error' or 'ignore'")
        if options and options.unknown_events == "ignore":
            discriminator, known_tags = _unknown_event_policy(adapter)
        request_headers = self.headers.copy()
        request_headers.update(headers)
        if options and options.headers:
            request_headers.update(options.headers)
        request_headers["Accept"] = "text/event-stream"
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        cursor = resume if isinstance(resume, str) else None
        if resume is not False:
            if method != "GET" or not canon_stream:
                raise ValueError("Only resumable GET streams can resume")
            if cursor is not None and not re.fullmatch(r"[!-~]+", cursor):
                raise ValueError("Invalid resume cursor")
            request_headers.pop("Last-Event-ID", None)
        failures = 0
        while True:
            if cursor is not None:
                request_headers["Last-Event-ID"] = cursor
            attempt = self._read_stream(
                path,
                method,
                adapter,
                decode=decode,
                operation_id=operation_id,
                canon_stream=canon_stream,
                problem_adapters=problem_adapters,
                http_problem_adapters=http_problem_adapters,
                query=query,
                request_headers=request_headers,
                body=body,
                options=options,
                discriminator=discriminator,
                known_tags=known_tags,
            )
            async with aclosing(attempt):
                while True:
                    try:
                        value, event_id = await anext(attempt)
                    except StopAsyncIteration:
                        return
                    except TransportError:
                        if resume is False or failures >= 3:
                            raise
                        await asyncio.sleep(0.1 * 2**failures)
                        failures += 1
                        break
                    if resume is not False:
                        if event_id is None or not re.fullmatch(r"[!-~]+", event_id):
                            raise EventStreamError("Missing or invalid event cursor")
                        cursor = event_id
                        failures = 0
                    yield value

    async def _read_stream[T, Result](
        self,
        path: str,
        method: str,
        adapter: TypeAdapter[T],
        *,
        decode: Callable[[T, str | None, str | None], Result],
        operation_id: str | None,
        canon_stream: bool,
        problem_adapters: Mapping[str, TypeAdapter[Any]] | None,
        http_problem_adapters: Mapping[str, TypeAdapter[Any]] | None,
        query: list[tuple[str, str]],
        request_headers: httpx.Headers,
        body: bytes | None,
        options: RequestOptions | None,
        discriminator: str | None,
        known_tags: frozenset[str],
    ) -> AsyncGenerator[tuple[Result, str | None], None]:
        try:
            async with self.open_stream(
                method,
                self.base_url + path,
                params=tuple(query),
                headers=request_headers,
                content=body,
                timeout=options.timeout_seconds
                if options and not isinstance(options.timeout_seconds, _Default)
                else httpx.USE_CLIENT_DEFAULT,
            ) as response:
                if not response.is_success:
                    raw = bytearray()
                    failure: httpx.HTTPError | None = None
                    try:
                        async for chunk in response.aiter_bytes():
                            raw.extend(chunk[: 65536 - len(raw)])
                            if len(raw) >= 65536:
                                break
                    except httpx.HTTPError as exc:
                        failure = exc
                    text = raw.decode("utf-8", errors="replace")
                    try:
                        details = _JSON_ADAPTER.validate_json(text) if text else None
                    except ValidationError:
                        details = text
                    if failure is not None:
                        raise HttpError(response, details) from failure
                    raise PROBLEMS.http(
                        response, details, adapters=http_problem_adapters
                    )
                media = (
                    response.headers.get("content-type", "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if media != "text/event-stream":
                    raise EventStreamError(
                        f"Expected text/event-stream, received {media!r}"
                    )
                async for frame in _iter_frames(response, strict=canon_stream):
                    event, payload = frame.event, frame.data
                    if canon_stream and event and event.startswith("canon."):
                        if event == "canon.complete":
                            try:
                                complete = _JSON_ADAPTER.validate_json(payload)
                            except ValidationError as exc:
                                raise EventStreamError(
                                    "Invalid canon.complete event"
                                ) from exc
                            if complete != {}:
                                raise EventStreamError("Invalid canon.complete event")
                            return
                        if event == "canon.problem":
                            try:
                                problem = parse_problem(
                                    _JSON_ADAPTER.validate_json(payload), embedded=True
                                )
                            except ValidationError as exc:
                                raise EventStreamError(
                                    "Invalid canon.problem event"
                                ) from exc
                            uri = problem_uri(problem)
                            selected = (
                                problem_adapters.get(uri) if problem_adapters else None
                            )
                            if selected is not None:
                                try:
                                    typed = selected.validate_python(
                                        _JSON_ADAPTER.validate_json(payload)
                                    )
                                except ValidationError as exc:
                                    raise EventStreamError(
                                        "Invalid declared event stream problem"
                                    ) from exc
                                raise PROBLEMS.embedded(uri, typed)
                            raise ProblemError(problem)
                        raise EventStreamError("Unknown Canon control event")
                    try:
                        yield (
                            decode(adapter.validate_json(payload), event, frame.id),
                            frame.id,
                        )
                    except ValidationError as exc:
                        if discriminator is not None:
                            try:
                                value = _JSON_ADAPTER.validate_json(payload)
                            except ValidationError:
                                pass
                            else:
                                if isinstance(value, dict):
                                    tag = value.get(discriminator)
                                    if isinstance(tag, str) and tag not in known_tags:
                                        continue
                        # Exclude input and arbitrary validator context from public
                        # diagnostics. The original cause remains available explicitly.
                        validation_errors = exc.errors(
                            include_input=False,
                            include_context=False,
                            include_url=False,
                        )
                        category: Literal["invalid_json", "invalid_event_schema"] = (
                            "invalid_json"
                            if any(
                                error["type"] == "json_invalid"
                                for error in validation_errors
                            )
                            else "invalid_event_schema"
                        )
                        raise EventStreamParseError(
                            payload,
                            operation_id=operation_id,
                            category=category,
                            validation_errors=validation_errors,
                        ) from exc
                if canon_stream:
                    raise TransportError("SSE connection ended without canon.complete")
        except httpx.DecodingError as exc:
            raise ProtocolError("Invalid HTTP response encoding") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise TransportError("SSE HTTP transport failed") from exc
        except UnicodeDecodeError as exc:
            raise EventStreamError("Invalid UTF-8 in SSE stream") from exc


@cache
def _unknown_event_policy[T](adapter: TypeAdapter[T]) -> tuple[str, frozenset[str]]:
    schema = adapter.json_schema()
    policy = schema.get("discriminator", {})
    discriminator = policy.get("propertyName")
    known_tags = frozenset(policy.get("mapping", {}))
    if not isinstance(discriminator, str) or not known_tags:
        raise ValueError(
            "unknown_events='ignore' requires a top-level discriminated event union"
        )
    return discriminator, known_tags


def _preserve_numbers[T](original: object, validated: T) -> T:
    if (
        type(original) is int
        and isinstance(validated, float)
        and validated.is_integer()
        and original == int(validated)
    ):
        return cast(T, original)
    if isinstance(original, list | tuple) and isinstance(validated, list):
        before = cast(Sequence[object], original)
        after = cast(list[object], validated)
        return cast(
            T,
            [
                _preserve_numbers(old, new)
                for old, new in zip(before, after, strict=True)
            ],
        )
    return validated
