import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from textwrap import dedent
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanKind, StatusCode
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Message, Scope

from fastapi_canon import Application, Background, Error, Feature, Inject, Router
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.opentelemetry import (
    OperationSpans,
    SdkProviders,
    Telemetry,
)
from fastapi_canon.integrations.opentelemetry.sqlalchemy import SqlAlchemyEngines
from tests.fixtures.mcp import connected
from tests.fixtures.telemetry import SpanCapture


def _options(
    capture: SpanCapture, *, operations: bool | OperationSpans = True
) -> Telemetry:
    return Telemetry(
        sdk=SdkProviders(tracer_provider=capture.provider), operation_spans=operations
    )


def _assert_private(capture: SpanCapture) -> None:
    for span in capture.spans:
        assert "private-" not in str(
            (span.name, span.attributes, span.events, span.status.description)
        )


def _assert_correlation(record: dict[str, Any], span: ReadableSpan) -> None:
    assert span.context is not None
    assert record["span_id"] == f"{span.context.span_id:016x}"
    assert record["trace_id"] == f"{span.context.trace_id:032x}"


async def test_job_spans_cover_cleanup_skip_empty_polls_and_correlate_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    finished = asyncio.Event()
    started = asyncio.Event()
    failed = asyncio.Event()
    attempts = 0
    identifiers: list[int] = []

    async def claim() -> AsyncIterator[str | None]:
        nonlocal attempts
        attempts += 1
        if attempts != 2:
            yield None
            return
        yield "private-payload"
        identifiers.append(trace.get_current_span().get_span_context().span_id)
        finished.set()

    jobs = Background()

    @jobs.consume(claim, poll_seconds=0.01)
    async def deliver(item: str) -> None:
        assert item == "private-payload"
        identifiers.append(trace.get_current_span().get_span_context().span_id)

    @jobs.listener()
    async def listen() -> None:
        started.set()
        await asyncio.Event().wait()

    @jobs.every(seconds=3600)
    async def refresh() -> None:
        failed.set()
        raise RuntimeError("private-message")

    with SpanCapture() as capture:
        app = Application(
            service="jobs",
            background=[jobs],
            integrations=[Logging(), _options(capture)],
        ).build(FastAPI())
        with capture.provider.get_tracer("test").start_as_current_span("startup"):
            async with asyncio.timeout(5), app.router.lifespan_context(app):
                await asyncio.gather(finished.wait(), started.wait(), failed.wait())
                assert not any(span.name.endswith(".listen") for span in capture.spans)
        spans = [s for s in capture.spans if s.name.startswith("job ")]
        assert len(spans) == 3
        assert all(span.parent is None for span in spans)
        consumed = capture.one(f"job {deliver.__qualname__}")
        assert consumed.context is not None
        assert identifiers == [consumed.context.span_id] * 2
        records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
        by_name = {r["job_name"]: r for r in records if r["event"].startswith("job.")}
        for handler, outcome in (
            (deliver, "ok"),
            (listen, "cancelled"),
            (refresh, "error"),
        ):
            span = capture.one(f"job {handler.__qualname__}")
            assert span.attributes is not None
            assert span.attributes["canon.operation.outcome"] == outcome
            assert (span.status.status_code == StatusCode.ERROR) == (outcome == "error")
            _assert_correlation(by_name[handler.__qualname__], span)
        _assert_private(capture)


@pytest.mark.parametrize("enabled", [False, True])
async def test_background_tracing_is_independent_of_logging(*, enabled: bool) -> None:
    jobs = Background()
    called = asyncio.Event()

    @jobs.listener()
    async def watch() -> None:
        called.set()

    with SpanCapture() as capture:
        app = Application(
            background=[jobs], integrations=[_options(capture, operations=enabled)]
        ).build(FastAPI())
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            await called.wait()
        assert len(capture.spans) == int(enabled)
        assert not trace.get_current_span().get_span_context().is_valid


@pytest.mark.parametrize(
    "spans",
    [
        pytest.param(OperationSpans(fastapi=False), id="no-fastapi"),
        pytest.param(OperationSpans(jobs=False), id="no-jobs"),
        pytest.param(OperationSpans(mcp=False), id="no-mcp"),
        pytest.param(OperationSpans(jobs=False, mcp=False), id="fastapi-only"),
    ],
)
async def test_operation_spans_are_independent(spans: OperationSpans) -> None:
    jobs = Background()
    called = asyncio.Event()
    router = Router(namespace="store")

    @jobs.listener()
    async def watch() -> None:
        called.set()

    @router.get("/health")
    async def health() -> str:
        return "ok"

    @router.mcp.tool()
    async def ping() -> str:
        return "pong"

    with SpanCapture() as capture:
        app = Application(
            features=[Feature(name="store", routers=[router])],
            background=[jobs],
            integrations=[Mcp(), _options(capture, operations=spans)],
        ).build(FastAPI())
        async with (
            connected(app) as client,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as http,
        ):
            await asyncio.wait_for(called.wait(), timeout=5)
            assert (await http.get("/health")).status_code == 200
            assert not (await client.call_tool("store_ping", {})).is_error
        names = {span.name for span in capture.spans}
        assert "GET /health" in names
        assert ("fastapi.endpoint" in names) == spans.fastapi
        assert (f"job {watch.__qualname__}" in names) == spans.jobs
        assert ("mcp.tool store_ping" in names) == spans.mcp


class Unknown(Exception):
    pass


async def test_mcp_operations_follow_http_and_only_report_declared_names(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = Router(namespace="store")
    missing = Error(error=Unknown, status=404, code="missing")
    called: list[int] = []

    @router.mcp.tool(raises=[missing])
    async def find(key: str) -> str:
        called.append(trace.get_current_span().get_span_context().span_id)
        raise Unknown(key)

    @router.mcp.prompt()
    async def summary(body: str) -> str:
        return body

    @router.mcp.resource("report://{value}")
    async def report(value: str) -> str:
        return value

    with SpanCapture() as capture:
        app = Application(
            service="store",
            features=[Feature(name="store", routers=[router])],
            integrations=[Logging(), _options(capture), Mcp(mask_error_details=True)],
        ).build(FastAPI())
        async with connected(app) as client:
            result = await client.call_tool(
                "store_find", {"key": "private-argument"}, raise_on_error=False
            )
            assert result.is_error
            await client.get_prompt("store_summary", {"body": "private-body"})
            await client.read_resource("report://store/private-record")
        tool = capture.one("mcp.tool store_find")
        prompt = capture.one("mcp.prompt store_summary")
        resource = capture.one("mcp.resource report://store/{value}")
        spans = [s for s in capture.spans if s.name.startswith("mcp.")]
        assert spans == [tool, prompt, resource]
        assert tool.context is not None and called == [tool.context.span_id]
        server_ids = {
            s.context.span_id
            for s in capture.spans
            if s.kind == SpanKind.SERVER and s.context is not None
        }
        records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
        operations = [
            r for r in records if r.get("logger") == "fastapi_canon.operations"
        ]
        for span, record in zip(spans, operations, strict=True):
            assert span.parent is not None and span.parent.span_id in server_ids
            assert span.attributes is not None
            assert span.attributes["canon.operation.outcome"] == record["outcome"]
            _assert_correlation(record, span)
        assert tool.status.status_code == StatusCode.ERROR
        assert (
            prompt.status.status_code == resource.status.status_code == StatusCode.UNSET
        )
        _assert_private(capture)


def test_native_http_endpoint_parents_only_one_span_per_sql_statement() -> None:
    router = Router()

    @router.get("/items/{key}")
    async def load(key: str, engine: Inject[AsyncEngine]) -> int:
        async with engine.connect() as connection:
            result = await connection.scalar(text("select length(:key)"), {"key": key})
            return int(result)

    with SpanCapture() as capture:
        options = Telemetry(
            sdk=SdkProviders(tracer_provider=capture.provider),
            resources=[SqlAlchemyEngines(capture_statement=True)],
        )
        app = Application(
            integrations=[Database(url="sqlite://"), options],
            features=[Feature(name="store", routers=[router])],
        ).build(FastAPI())
        with TestClient(app) as client:
            response = client.get(
                "/items/private-value?q=private-query",
                headers={"authorization": "Bearer private-token"},
            )
            assert response.json() == len("private-value")
        endpoint = capture.one("fastapi.endpoint")
        server = capture.one("GET /items/{key}")
        assert endpoint.parent is not None and server.context is not None
        assert endpoint.parent.span_id == server.context.span_id
        queries = [s for s in capture.spans if s.kind == SpanKind.CLIENT]
        assert len(queries) == 2
        assert [s.attributes["db.query.text"] for s in queries if s.attributes] == [
            "BEGIN",
            "select length(?)",
        ]
        for query in queries:
            assert endpoint.context is not None and query.parent is not None
            assert query.parent.span_id == endpoint.context.span_id
        _assert_private(capture)


@pytest.mark.parametrize(
    ("outcome", "problem", "status"),
    [
        ("ok", None, StatusCode.UNSET),
        ("error", "internal_error", StatusCode.ERROR),
        ("cancelled", None, StatusCode.ERROR),
    ],
)
async def test_sse_reuses_one_live_server_span_after_the_first_item(
    outcome: str,
    problem: str | None,
    status: StatusCode,
) -> None:
    router = Router()
    sent = asyncio.Event()
    active: list[int] = []
    closed = asyncio.Event()

    @router.sse.get("/events")
    async def events() -> AsyncIterator[str]:
        try:
            active.append(trace.get_current_span().get_span_context().span_id)
            yield "private-item"
            await sent.wait()
            if outcome == "error":
                raise RuntimeError("private-error")
            if outcome == "cancelled":
                await asyncio.Event().wait()
        finally:
            closed.set()

    async def receive() -> Message:
        await sent.wait()
        if outcome != "cancelled":
            await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if (
            message["type"] == "http.response.body"
            and b"private-item" in message["body"]
        ):
            assert not any(s.kind == SpanKind.SERVER for s in capture.spans)
            sent.set()

    scope: Scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/events",
        "query_string": b"",
        "headers": [],
        "scheme": "http",
    }
    with SpanCapture() as capture:
        app = Application(
            features=[Feature(name="events", routers=[router])],
            integrations=[_options(capture)],
        ).build(FastAPI())
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            await app(scope, receive, send)
        assert sent.is_set() and closed.is_set()
        server = capture.one("GET /events")
        assert server.context is not None and active == [server.context.span_id]
        assert server.attributes is not None
        assert server.attributes["canon.stream.outcome"] == outcome
        assert server.attributes.get("canon.problem.code") == problem
        assert server.status.status_code == status
        assert [s for s in capture.spans if s.kind == SpanKind.SERVER] == [server]
        _assert_private(capture)


def test_global_sdk_traces_one_safe_operation_without_changing_client_spans() -> None:
    program = dedent("""
        import asyncio
        from fastapi import FastAPI
        from opentelemetry import trace
        from opentelemetry.trace import SpanKind
        from fastapi_canon import Application, Feature, Router
        from fastapi_canon.integrations.mcp import Mcp
        from fastapi_canon.integrations.opentelemetry import Telemetry
        from tests.fixtures.mcp import connected
        from tests.fixtures.telemetry import SpanCapture

        async def run():
            router = Router(namespace="products")

            @router.mcp.tool()
            async def ping() -> str:
                return "pong"

            @router.mcp.resource("report://{value}")
            async def report(value: str) -> str:
                return value

            with SpanCapture() as capture:
                trace.set_tracer_provider(capture.provider)
                app = Application(
                    features=[Feature(name="products", routers=[router])],
                    integrations=[Telemetry(), Mcp()],
                ).build(FastAPI())
                async with connected(app) as client:
                    await client.call_tool("products_ping", {})
                    await client.read_resource("report://products/private-record")
                server = [s for s in capture.spans if s.kind != SpanKind.CLIENT]
                for span in server:
                    assert "private-" not in str((span.name, span.attributes, span.events))
                    assert "fastmcp.span.seam" not in span.attributes
                tool = capture.one("mcp.tool products_ping")
                resource = capture.one("mcp.resource report://products/{value}")
                for span in (tool, resource):
                    assert span.attributes["canon.operation.outcome"] == "ok"
                    assert any(s.kind is SpanKind.SERVER and
                               s.context.span_id == span.parent.span_id for s in server)
                assert any(s.kind is SpanKind.CLIENT and
                           s.attributes.get("mcp.method.name") == "resources/read"
                           for s in capture.spans)

        asyncio.run(run())
    """)
    result = subprocess.run(
        [sys.executable, "-c", program],
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
