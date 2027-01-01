import asyncio
from collections.abc import AsyncIterator
from enum import StrEnum

import httpx
import pytest
from fastapi import FastAPI
from pydantic import TypeAdapter, ValidationError

from fastapi_canon import Application, Feature, Router
from fastapi_canon.codegen.openapi import export_schema
from fastapi_canon.sse.codegen import build_ir, generate_python
from tests.fixtures.sse.agent_runs import app
from tests.fixtures.sse.agent_runs.generated_python import (
    Client,
    EventStreamParseError,
    HttpError,
    ProtocolError,
    RequestOptions,
    RunEvent,
    RunEventType,
    RunRequest,
    TransportError,
)
from tests.fixtures.sse.agent_runs.generated_python.transport.sse.runtime import (
    Transport,
    iter_sse,
)
from tests.unit.sse.codegen.helpers import load_models, load_package


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], *, stall: bool = False):
        self.chunks = chunks
        self.stall = stall
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


class FailingChunks(Chunks):
    async def __aiter__(self):
        async for chunk in super().__aiter__():
            yield chunk
        raise httpx.ReadError("connection lost")


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([], id="before-first-chunk"),
        pytest.param([b'{"detail":'], id="after-partial-body"),
    ],
)
async def test_failed_error_body_preserves_status_response_and_cause(chunks):
    source = FailingChunks(chunks)
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    503, headers={"X-Error": "upstream"}, stream=source
                )
            )
        ) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        with pytest.raises(HttpError) as raised:
            _ = [event async for event in client.stream_run_events(run_id="x")]
        assert raised.value.status == 503
        assert raised.value.response.headers["X-Error"] == "upstream"
        assert isinstance(raised.value.__cause__, httpx.ReadError)
        assert raised.value.details == ('{"detail":' if chunks else None)
        assert source.closed


@pytest.mark.parametrize(
    ("payload", "details"),
    [
        (b'{"detail":"denied"}', {"detail": "denied"}),
        (b"proxy failed", "proxy failed"),
        (b"", None),
    ],
)
async def test_http_errors_keep_json_text_empty_details_and_close(payload, details):
    source = Chunks([payload])
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(403, stream=source))
        ) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        with pytest.raises(HttpError) as raised:
            _ = [event async for event in client.stream_run_events(run_id="x")]
        assert raised.value.details == details
        assert raised.value.status == 403
        assert source.closed


async def test_error_diagnostics_stop_at_64_kib_and_close():
    source = FailingChunks([b"x" * 100_000])
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(502, stream=source))
        ) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        with pytest.raises(HttpError) as raised:
            _ = [event async for event in client.stream_run_events(run_id="x")]
        assert raised.value.details == "x" * 65536
        assert raised.value.__cause__ is None
        assert source.closed


@pytest.mark.parametrize(
    ("media", "payload", "message"),
    [
        ("text/html", b"html", "Expected text/event-stream"),
        ("", b"", "Expected text/event-stream"),
        ("text/event-stream", b"\xff", "Invalid UTF-8"),
        ("text/event-stream", b'data: "\xff"\n\n', "Invalid UTF-8"),
    ],
)
async def test_unusable_answers_close_responses(media, payload, message):
    source = Chunks([payload])
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, headers={"Content-Type": media}, stream=source
                )
            )
        ) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        with pytest.raises(ProtocolError, match=message):
            _ = [event async for event in client.stream_run_events(run_id="x")]
        assert source.closed


async def test_connect_failure_retains_original_cause():
    def handler(request):
        raise httpx.ConnectError("offline", request=request)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        with pytest.raises(TransportError) as raised:
            _ = [event async for event in client.stream_run_events(run_id="x")]
        assert isinstance(raised.value.__cause__, httpx.ConnectError)


async def test_read_failure_after_an_event_closes_response():
    source = FailingChunks([b'data: {"type":"run.completed","run_id":"ok"}\n\n'])
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, headers={"Content-Type": "text/event-stream"}, stream=source
                )
            )
        ) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        events = client.stream_run_events(run_id="x")
        assert (await anext(events)).run_id == "ok"
        with pytest.raises(TransportError) as raised:
            await anext(events)
        assert isinstance(raised.value.__cause__, httpx.ReadError)
        assert source.closed


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
async def test_python_parser_line_endings_metadata_and_eof(newline):
    payload = newline.join(
        [": ping", "", "event: ignored", "id: 1", "", "data: 1", "", "data: 2"]
    )
    response = httpx.Response(200, stream=Chunks([payload.encode()]))
    assert [item async for item in iter_sse(response)] == ["1", "2"]


async def test_sdk_owned_client_is_closed_by_context_manager(monkeypatch):
    http = httpx.AsyncClient()
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: http)
    async with Client("http://example.test"):
        assert not http.is_closed
    assert http.is_closed


async def test_sdk_validates_stream_arguments_before_iteration():
    async with Client("http://example.test") as client:
        with pytest.raises(ValidationError):
            client.stream_run_events(run_id="demo", delay=-1)


def test_optional_literal_defaults_produce_valid_discriminator_models(tmp_path):
    document = export_schema(app)
    started = document["components"]["schemas"]["RunStarted"]
    started["required"].remove("type")
    started["properties"]["type"]["default"] = "run.started"
    files = generate_python(build_ir(document))
    with load_models(tmp_path, files) as module:
        event = module.RunStarted(run_id="default")
        assert event.type is module.RunEventType.RUN_STARTED
        assert event.model_dump(mode="json", exclude_unset=True) == {
            "type": "run.started",
            "run_id": "default",
        }
        parsed = TypeAdapter(module.RunEvent).validate_json(
            '{"type":"run.started","run_id":"ok"}'
        )
        assert parsed.type is module.RunEventType.RUN_STARTED


async def test_python_client_keeps_parameters_named_like_its_locals(tmp_path):
    received = []
    router = Router()

    @router.sse.get("/search", operation_id="events.search")
    async def search(
        query: str, headers: str, content: str, adapter: str
    ) -> AsyncIterator[str]:
        received.append((query, headers, content, adapter))
        yield query

    app = Application(features=[Feature(name="events", routers=[router])]).build(
        FastAPI()
    )
    files = generate_python(build_ir(export_schema(app)))
    with load_package(tmp_path / "search_sdk", files) as module:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport) as http,
            module.Client("http://example.test", http_client=http) as client,
        ):
            stream = client.events.search(
                query="needle", headers="h", content="c", adapter="a"
            )
            events = [event async for event in stream]

    assert events == ["needle"]
    assert received == [("needle", "h", "c", "a")]


async def test_python_parser_all_boundaries_and_multiline_eof():
    raw = (
        '\ufeff: ping\r\n\r\ndata: {\r\ndata: "text":"世界 👋"}\r\n\r\ndata: 2'
    ).encode()
    for cut in range(len(raw) + 1):
        response = httpx.Response(200, stream=Chunks([raw[:cut], raw[cut:]]))
        assert [data async for data in iter_sse(response)] == [
            '{\n"text":"世界 👋"}',
            "2",
        ]
    response = httpx.Response(200, stream=Chunks([bytes([value]) for value in raw]))
    assert len([data async for data in iter_sse(response)]) == 2


@pytest.mark.parametrize(
    "partial",
    [
        pytest.param(b'id: 4\ndata: "caf', id="before-character"),
        pytest.param(b'id: 4\ndata: "caf\xc3', id="inside-character"),
        pytest.param(b'id: 4\ndata: "caf\xc3\xa9', id="after-character"),
    ],
)
async def test_resume_continues_after_a_truncated_frame(partial):
    bodies = [
        b'id: 3\ndata: "three"\n\n' + partial,
        'id: 4\ndata: "café"\n\nevent: canon.complete\ndata: {}\n\n'.encode(),
    ]
    cursors = []

    def handler(request):
        body = bodies[len(cursors)]
        cursors.append(request.headers.get("Last-Event-ID"))
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, stream=Chunks([body])
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        events = Transport("http://example.test", http_client=http).stream(
            "/log",
            "GET",
            TypeAdapter(str),
            decode=lambda data, _event, _id: data,
            canon_stream=True,
            resume=True,
            query=[],
            headers={},
        )
        assert [event async for event in events] == ["three", "café"]
    assert cursors == [None, "3"]


async def test_python_generated_requests_models_errors_and_client_ownership():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("Authorization") != "Bearer token":
            return httpx.Response(403, json={"detail": "Denied"})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=Chunks(
                [
                    b'data: {"type":"run.completed","run_id":"ok"}\n\n'
                    b"event: canon.complete\ndata: {}\n\n"
                ]
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        async with Client(
            "http://example.test/",
            headers={"Authorization": "Bearer token"},
            http_client=http,
        ) as client:
            events = [
                event
                async for event in client.stream_run_events(run_id="a/b ?", delay=0)
            ]
            assert events[0].type == "run.completed"
            assert isinstance(events[0].type, StrEnum)
            assert events[0].type is RunEventType.RUN_COMPLETED
            assert events[0].run_id == "ok"
            assert requests[-1].url.raw_path == b"/v1/runs/a%2Fb%20%3F/events?delay=0"
            events = [
                event
                async for event in client.stream_prompt(
                    run_id="ok", body=RunRequest(prompt="Hello")
                )
            ]
            assert events[0].type == "run.completed"
            assert requests[-1].method == "POST"
            assert requests[-1].content == b'{"prompt":"Hello"}'
        assert not http.is_closed
        async with Client("http://example.test", http_client=http) as client:
            with pytest.raises(HttpError) as raised:
                _ = [event async for event in client.stream_run_events(run_id="x")]
            assert raised.value.status == 403
            assert raised.value.details == {"detail": "Denied"}


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (None, 0.25),
        (RequestOptions(), 0.25),
        (RequestOptions(headers={"X-Test": "yes"}), 0.25),
        (RequestOptions(timeout_seconds=None), None),
        (RequestOptions(timeout_seconds=0.5), 0.5),
    ],
)
async def test_request_timeouts_inherit_override_or_disable(options, expected):
    def handler(request):
        assert request.extensions["timeout"] == dict.fromkeys(
            ("connect", "read", "write", "pool"), expected
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=(
                'data: {"type":"run.completed","run_id":"ok"}\n\n'
                "event: canon.complete\ndata: {}\n\n"
            ),
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=0.25) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        assert (
            len(
                [
                    event
                    async for event in client.stream_run_events(
                        run_id="ok", options=options
                    )
                ]
            )
            == 1
        )


async def test_python_stream_close_cancellation_and_validation():
    async with asyncio.timeout(10):
        for payload in (
            b"broken",
            b'{"type":"unknown"}',
            b'{"type":"token.delta","text":1}',
        ):
            source = Chunks([b"data: " + payload + b"\n\n"])
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _, source=source: httpx.Response(
                        200,
                        headers={"Content-Type": "text/event-stream"},
                        stream=source,
                    )
                )
            ) as http:
                async with Client("http://example.test", http_client=http) as client:
                    with pytest.raises(EventStreamParseError):
                        _ = [
                            event
                            async for event in client.stream_run_events(run_id="x")
                        ]
                assert source.closed
        source = Chunks(
            [b'data: {"type":"token.delta","text":"hello"}\n\n'], stall=True
        )
        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _: httpx.Response(
                        200,
                        headers={"Content-Type": "text/event-stream"},
                        stream=source,
                    )
                )
            ) as http,
            Client("http://example.test", http_client=http) as client,
        ):
            events = client.stream_run_events(run_id="x")
            assert (await anext(events)).type == "token.delta"
            await events.aclose()
            assert source.closed
            source.closed = False
            events = client.stream_run_events(run_id="x")
            await anext(events)
            task = asyncio.create_task(anext(events))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert source.closed


def test_python_generation_is_deterministic():
    contract = build_ir(export_schema(app))
    assert generate_python(contract) == generate_python(contract)


def test_the_event_union_validates_into_the_tagged_model():
    event = TypeAdapter(RunEvent).validate_json('{"type":"token.delta","text":"typed"}')
    assert event.text == "typed"


@pytest.mark.parametrize(
    ("settings", "options", "expected"),
    [
        ({}, None, httpx.Timeout(None, connect=10.0)),
        ({"timeout_seconds": 4.0}, None, httpx.Timeout(4)),
        ({"timeout_seconds": None}, None, httpx.Timeout(None)),
        (
            {"timeout_seconds": 4.0},
            RequestOptions(timeout_seconds=2.0),
            httpx.Timeout(2),
        ),
    ],
)
async def test_sdk_owned_client_stream_timeouts(
    monkeypatch, settings, options, expected
):
    def handler(request):
        assert request.extensions["timeout"] == expected.as_dict()
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content="event: canon.complete\ndata: {}\n\n",
        )

    factory = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: factory(transport=httpx.MockTransport(handler), **kw),
    )
    async with Client("http://example.test", **settings) as client:
        events = client.stream_run_events(run_id="demo", options=options)
        assert [event async for event in events] == []
