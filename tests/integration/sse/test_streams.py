import asyncio
import copy
import importlib
import json
import sys
from collections.abc import AsyncIterator, Iterator
from http import HTTPMethod
from pathlib import Path
from typing import Any

import httpx
import pytest
from dishka import Scope, provide
from fastapi import APIRouter, Depends, FastAPI
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope as ASGIScope, Send

from examples.streams.app import (
    RunCompleted,
    RunEvent,
    RunNotFound,
    RunProvider,
    RunService,
    app,
    authentication_required,
    create_app,
    feature,
    router,
    run_not_found,
)
from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Router,
    public,
)
from fastapi_canon.codegen.openapi import export_schema
from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError
from tests.fixtures.generation import run_generate, stream_sdk

AUTH = {"Authorization": "Bearer demo"}


@pytest.fixture
def stream_app() -> FastAPI:
    return create_app()


def test_feature_discovers_stream_errors() -> None:
    assert tuple(feature.error_registry or ()) == (
        authentication_required,
        run_not_found,
    )


def test_shared_and_local_raises_are_deduplicated_with_shared_status() -> None:
    other = Error(
        error=KeyError, status=404, code="other_missing", title="Other missing"
    )
    combined = Router(requires=public, raises=[run_not_found, run_not_found])

    @combined.get(
        "/events",
        response_class=EventSourceResponse,
        raises=[run_not_found, other, other],
    )
    async def events() -> AsyncIterator[RunEvent]:
        yield RunCompleted(run_id=1)

    application = Composition(
        features=(Feature(name="events", routers=[combined]),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    ).build(FastAPI())
    schema = application.openapi()
    response = schema["paths"]["/events"]["get"]["responses"]["404"]
    problem = response["content"]["application/problem+json"]["schema"]
    assert len(problem["oneOf"]) == 2
    assert set(problem["discriminator"]["mapping"]) == {
        "https://example.test/problems/run_not_found",
        "https://example.test/problems/other_missing",
    }


@pytest.mark.parametrize("scope", ["router", "operation"])
@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"raises": "invalid"}, "must be a sequence"),
        ({"raises": [object()]}, "Error instance"),
    ],
)
def test_invalid_canon_declarations(
    scope: str, options: dict[str, Any], message: str
) -> None:
    with pytest.raises(ErrorConfigurationError, match=message):
        if scope == "router":
            Router(**options)
        else:
            selected = Router(requires=public)

            @selected.get(
                "/events",
                response_class=EventSourceResponse,
                raises=options.get("raises", ()),
            )
            async def events() -> AsyncIterator[RunEvent]:
                yield RunCompleted(run_id=1)


@pytest.mark.parametrize("method", [HTTPMethod.GET, HTTPMethod.POST])
def test_domain_errors_from_dependencies_are_problem_responses(
    method: HTTPMethod, stream_app: FastAPI
) -> None:
    with TestClient(stream_app) as client:
        unauthenticated = client.request(method, "/runs/1/events", json={"steps": 1})
        missing = client.request(
            method, "/runs/0/events", headers=AUTH, json={"steps": 1}
        )
    for response, status, code in (
        (unauthenticated, 401, "authentication_required"),
        (missing, 404, "run_not_found"),
    ):
        assert response.status_code == status
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["status"] == status
        assert response.json()["code"] == code
        assert response.json()["type"] == f"https://example.test/problems/{code}"


def test_http_exception_and_request_validation_are_normalized(
    stream_app: FastAPI,
) -> None:
    with TestClient(stream_app) as client:
        denied = client.get(
            "/runs/1/events", headers={"Authorization": "Bearer forbidden"}
        )
        invalid_path = client.get("/runs/invalid/events", headers=AUTH)
        invalid_body = client.post(
            "/runs/1/events", headers=AUTH, json={"steps": "private input"}
        )
    assert denied.status_code == 403
    assert denied.json()["code"] == "http_403"
    assert denied.json()["detail"] == "Access denied"
    for response in (denied, invalid_path, invalid_body):
        assert response.headers["content-type"] == "application/problem+json"
    for response in (invalid_path, invalid_body):
        assert response.status_code == 422
        assert response.json()["code"] == "validation_error"
        assert "private input" not in response.text


@pytest.mark.parametrize(
    ("method", "event_count"), [(HTTPMethod.GET, 3), (HTTPMethod.POST, 4)]
)
def test_successful_typed_streams(
    method: HTTPMethod, event_count: int, stream_app: FastAPI
) -> None:
    with TestClient(stream_app) as client:
        response = client.request(
            method, "/runs/7/events", headers=AUTH, json={"steps": 2}
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events[-2] == {"type": "run.completed", "run_id": 7}
    assert events[-1] == {}
    assert response.text.endswith("event: canon.complete\ndata: {}\n\n")
    assert events[0] == {"type": "run.progress", "step": 1}
    assert len(events) == event_count


@pytest.mark.parametrize("with_errors", [False, True])
def test_sync_generators_and_composition_router_factory(with_errors: bool) -> None:
    sync = Router(
        requires=public,
        raises=[run_not_found] if with_errors else (),
    )

    @sync.get("/sync", response_class=EventSourceResponse)
    def events() -> Iterator[RunEvent]:
        yield RunCompleted(run_id=2)

    application = Composition(
        features=(Feature(name="sync", routers=[sync]),),
        router_factory=lambda: Router(prefix="/api"),
    ).build(FastAPI())
    with TestClient(application) as client:
        assert '"run_id":2' in client.get("/api/sync").text
    responses = application.openapi()["paths"]["/api/sync"]["get"]["responses"]
    assert ("404" in responses) is with_errors


def test_feature_discovers_stream_and_rest_registries_together() -> None:
    class OtherMissing(Exception):
        pass

    other_missing = Error(
        error=OtherMissing, status=404, code="other_missing", title="Other missing"
    )
    rest = Router(requires=public)

    @rest.get("/rest", raises=[other_missing])
    async def missing() -> None:
        raise OtherMissing

    mixed = Feature(name="mixed", routers=[router, rest], providers=[RunProvider])
    assert tuple(mixed.error_registry or ()) == (
        authentication_required,
        run_not_found,
        other_missing,
    )
    application = Composition(features=(mixed,)).build(FastAPI())
    with TestClient(application) as client:
        assert client.get("/rest").json()["code"] == "other_missing"
        assert (
            client.get("/runs/0/events", headers=AUTH).json()["code"] == "run_not_found"
        )
    assert "OtherMissingProblem" in application.openapi()["components"]["schemas"]


@pytest.mark.parametrize(
    ("options", "exception"),
    [
        ({"methods": [HTTPMethod.DELETE]}, ConfigurationError),
        ({"response_model": dict[str, str]}, ConfigurationError),
        ({"response_model_exclude_none": True}, ConfigurationError),
        ({"status_code": 204}, ConfigurationError),
    ],
)
def test_native_stream_contract_validation_is_preserved(
    options: dict[str, Any], exception: type[Exception]
) -> None:
    with pytest.raises(exception):
        Router().api_route("/events", response_class=EventSourceResponse, **options)


def test_native_stream_endpoint_must_be_a_typed_generator() -> None:
    with pytest.raises(ConfigurationError, match="generator"):

        @Router().get("/events", response_class=EventSourceResponse)
        async def invalid() -> RunCompleted:
            return RunCompleted(run_id=1)


def test_http_method_enum_supports_multiple_native_stream_methods() -> None:
    selected = Router(requires=public)

    @selected.api_route(
        "/events",
        response_class=EventSourceResponse,
        methods=[HTTPMethod.GET, HTTPMethod.POST],
    )
    async def events() -> AsyncIterator[RunEvent]:
        yield RunCompleted(run_id=1)

    application = FastAPI()
    application.include_router(selected)
    with TestClient(application) as client:
        for method in (HTTPMethod.GET, HTTPMethod.POST):
            response = client.request(method, "/events")
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
        assert client.put("/events").status_code == 405


@pytest.mark.parametrize(
    ("operation_id", "expected"),
    [
        (None, {"get": "events_get", "post": "events_post"}),
        ("feed", {"get": "feed_get", "post": "feed_post"}),
    ],
    ids=["generated", "explicit"],
)
def test_multi_method_stream_builds_with_one_operation_per_method(
    operation_id: str | None, expected: dict[str, str]
) -> None:
    selected = Router(requires=public)

    @selected.api_route(
        "/events",
        response_class=EventSourceResponse,
        methods=[HTTPMethod.GET, HTTPMethod.POST],
        operation_id=operation_id,
    )
    async def events() -> AsyncIterator[RunEvent]:
        yield RunCompleted(run_id=1)

    application = Composition(
        features=[Feature(name="events", routers=[selected])]
    ).build(FastAPI())

    with TestClient(application) as client:
        statuses = [client.request(verb, "/events").status_code for verb in expected]
        operations = client.get("/openapi.json").json()["paths"]["/events"]

    assert statuses == [200, 200]
    assert {verb: operations[verb]["operationId"] for verb in expected} == expected


@pytest.mark.parametrize("method", [HTTPMethod.GET, HTTPMethod.POST])
def test_stream_service_uses_independent_scope_after_http_cleanup(
    method: HTTPMethod,
) -> None:
    calls: list[str] = []

    class TrackedRunService(RunService):
        closed = False

        async def require_existing(self, run_id: int) -> None:
            assert not self.closed
            calls.append("check")
            await super().require_existing(run_id)

        async def events(
            self, run_id: int, *, steps: int = 1
        ) -> AsyncIterator[RunEvent]:
            assert not self.closed
            calls.append("stream")
            async for event in super().events(run_id, steps=steps):
                yield event
            assert not self.closed
            calls.append("stream done")

    class TrackedRunProvider(RunProvider):
        @provide(scope=Scope.REQUEST, override=True)
        async def run_service(self) -> AsyncIterator[RunService]:
            service = TrackedRunService()
            calls.append("service open")
            try:
                yield service
            finally:
                service.closed = True
                calls.append("service close")

    application = Composition(
        features=(
            Feature(name="tracked", routers=[router], providers=[TrackedRunProvider]),
        )
    ).build(FastAPI())

    async def recorded_app(scope: ASGIScope, receive: Receive, send: Send) -> None:
        async def record_start(message: Message) -> None:
            if message["type"] == "http.response.start":
                calls.append(f"HTTP {message['status']}")
            await send(message)

        await application(scope, receive, record_start)

    with TestClient(recorded_app) as client:
        success = client.request(
            method, "/runs/1/events", headers=AUTH, json={"steps": 2}
        )
        assert success.status_code == 200
        assert [call for call in calls if not call.startswith("HTTP ")] == [
            "service open",
            "check",
            "service close",
            "service open",
            "stream",
            "stream done",
            "service close",
        ]
        assert calls.count("HTTP 200") == 1
        assert calls.index("service close") < calls.index("HTTP 200")
        calls.clear()
        missing = client.request(
            method, "/runs/0/events", headers=AUTH, json={"steps": 2}
        )
        assert missing.status_code == 404
        assert missing.headers["content-type"] == "application/problem+json"
        assert missing.json()["code"] == "run_not_found"
        assert calls == ["service open", "check", "service close", "HTTP 404"]


def test_compilation_preserves_entire_native_sse_contract() -> None:
    native = APIRouter()

    @native.get(
        "/{run_id}",
        response_class=EventSourceResponse,
        response_description="Event stream of JSON events",
    )
    async def events(run_id: int) -> AsyncIterator[RunEvent]:
        yield RunCompleted(run_id=run_id)

    application = FastAPI()
    application.include_router(native)
    expected = application.openapi()["paths"]["/{run_id}"]["get"]["responses"]["200"]
    schema = app.openapi()
    for method in ("get", "post"):
        responses = schema["paths"]["/runs/{run_id}/events"][method]["responses"]
        operation = schema["paths"]["/runs/{run_id}/events"][method]
        business_response = copy.deepcopy(responses["200"])
        business_response["content"]["text/event-stream"]["itemSchema"] = operation[
            "x-canon-stream"
        ]["businessItemSchema"]
        assert business_response == expected
        media = responses["200"]["content"]["text/event-stream"]
        payload = operation["x-canon-stream"]["businessItemSchema"]["properties"][
            "data"
        ]["contentSchema"]
        assert len(media["itemSchema"]["oneOf"]) == 3
        if "$ref" in payload:
            payload = schema["components"]["schemas"][payload["$ref"].rsplit("/", 1)[1]]
        assert len(payload["oneOf"]) == 2
        assert payload["discriminator"]["propertyName"] == "type"
        assert set(responses) >= {"200", "401", "403", "404", "422"}
        for status in ("401", "403", "404", "422"):
            assert set(responses[status]["content"]) == {"application/problem+json"}
    assert "RunCompleted" in schema["components"]["schemas"]
    replaced = {"HTTPValidationError", "ValidationError"}
    for name, definition in application.openapi()["components"]["schemas"].items():
        if name not in replaced:
            assert schema["components"]["schemas"][name] == definition
    assert not replaced & set(schema["components"]["schemas"])
    assert "RunNotFoundProblem" in schema["components"]["schemas"]
    assert "x-fastapi-canon" not in json.dumps(schema)


def test_composition_dependency_preserves_typed_sse_and_runs_before_streaming() -> None:
    selected = Router(requires=public)

    @selected.get(
        "/policy-events", response_class=EventSourceResponse, raises=[run_not_found]
    )
    async def events() -> AsyncIterator[RunEvent]:
        yield RunCompleted(run_id=1)

    baseline = Composition(
        features=(Feature(name="baseline", routers=[selected]),)
    ).build(FastAPI())
    expected = baseline.openapi()["paths"]["/policy-events"]["get"]["responses"]["200"]

    def require_run() -> None:
        raise RunNotFound(1)

    application = Composition(
        features=(Feature(name="events", routers=[selected]),),
        router_factory=lambda: Router(
            dependencies=[Depends(require_run)], raises=[run_not_found]
        ),
    ).build(FastAPI())
    responses = application.openapi()["paths"]["/policy-events"]["get"]["responses"]
    assert responses["200"] == expected
    assert responses["404"]["content"]["application/problem+json"]["schema"] == {
        "$ref": "#/components/schemas/RunNotFoundProblem"
    }
    response = TestClient(application).get("/policy-events")
    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"


def test_generator_body_errors_happen_after_response_start() -> None:
    selected = Router(requires=public)
    calls: list[str] = []

    async def before_start() -> None:
        calls.append("dependency")

    @selected.get(
        "/late/{run_id}",
        response_class=EventSourceResponse,
        raises=[run_not_found],
        dependencies=[Depends(before_start)],
    )
    async def late(run_id: int) -> AsyncIterator[RunEvent]:
        calls.append("generator")
        if run_id == 0:
            raise RunNotFound
        yield RunCompleted(run_id=run_id)

    application = Composition(
        features=(Feature(name="late", routers=[selected]),)
    ).build(FastAPI())
    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/late/0")
    assert calls == ["dependency", "generator"]
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "application/problem+json" not in response.text


GENERATED_PROBLEM_MODELS = (
    "RunCompleted",
    "RunNotFoundProblem",
    "AuthenticationRequiredProblem",
    "RequestValidationProblem",
    "Http403Problem",
)


def export_and_generate(root: Path, language: str) -> str:
    pytest.importorskip("jinja2")

    cached = copy.deepcopy(app.openapi())
    document = export_schema(app)
    assert document["openapi"] == "3.2.0"
    assert app.openapi() == cached
    sdk = stream_sdk(language)
    if language == "python":
        sdk["python-http-client"] = "httpx"
    targets = {"sdk": sdk}
    application = "examples.streams.app:app"
    assert run_generate(root, targets, app=application) == 0
    assert json.loads((root / "contracts/openapi.json").read_text()) == document
    assert run_generate(root, targets, "--check", app=application) == 0
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in (root / "sdk").rglob("*")
        if path.is_file()
    )


@pytest.fixture
def sdk_root(tmp_path: Path) -> Iterator[Path]:
    sys.path.insert(0, str(tmp_path))
    yield tmp_path
    sys.path.remove(str(tmp_path))
    for name in tuple(sys.modules):
        if name == "sdk" or name.startswith("sdk."):
            del sys.modules[name]


def test_export_and_generate_typescript_client(tmp_path: Path) -> None:
    source = export_and_generate(tmp_path, "typescript")
    missing = [name for name in GENERATED_PROBLEM_MODELS if name not in source]
    assert missing == []


def test_export_and_generate_python_client(sdk_root: Path) -> None:
    source = export_and_generate(sdk_root, "python")
    missing = [name for name in GENERATED_PROBLEM_MODELS if name not in source]
    assert missing == []
    sdk = importlib.import_module("sdk")
    event = sdk.RunCompleted(type="run.completed", run_id=1)
    assert event.run_id == 1

    async def consume() -> None:
        application = create_app()
        transport = httpx.ASGITransport(app=application)
        async with (
            application.router.lifespan_context(application),
            httpx.AsyncClient(transport=transport, base_url="http://test") as http,
            sdk.ApiClient("http://test", http_client=http) as client,
        ):
            received = [
                event
                async for event in client.run_events(
                    run_id=7, authorization="Bearer demo"
                )
            ]
            assert received[-1].run_id == 7
            posted = [
                event
                async for event in client.create_run_events(
                    run_id=7,
                    authorization="Bearer demo",
                    body=sdk.RunRequest(steps=2),
                )
            ]
            assert len(posted) == 3
            assert posted[-1].run_id == 7
            with pytest.raises(sdk.ProblemError) as raised:
                _ = [
                    event
                    async for event in client.run_events(
                        run_id=0, authorization="Bearer demo"
                    )
                ]
            assert raised.value.problem.status == 404
            assert isinstance(raised.value.problem, sdk.RunNotFoundProblem)
            assert raised.value.problem.code == "run_not_found"

    asyncio.run(consume())
