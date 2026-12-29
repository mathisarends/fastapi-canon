import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import closing, suppress
from typing import Annotated, Any

import pytest
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, TypeAdapter

from examples.sse.agent_runs import app
from fastapi_canon import Composition, Feature, Router, public as public_access
from fastapi_canon.codegen.openapi import export_schema
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations import Logging
from fastapi_canon.sse.codegen import build_ir, generate_python
from tests.unit.sse.codegen.helpers import load_models


class Event(BaseModel):
    value: str


class ContractEvent(BaseModel):
    public: str = Field(alias="external-value")
    secret: str
    nullable: str | None


type UntypedEvent = Any


def test_get_post_validation_auth_and_serialization():
    with TestClient(app) as client:
        response = client.get("/v1/runs/abc/events?delay=0")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert '"run_id":"abc"' in response.text
        assert "世界" in response.text
        assert response.headers["x-accel-buffering"] == "no"
        assert client.get("/v1/runs/abc/events?delay=-1").status_code == 422
        url = "/v1/runs/abc/events"
        assert client.post(url, json={"prompt": "Hello"}).status_code in (401, 403)
        headers = {"Authorization": "Bearer demo-token"}
        response = client.post(url, json={"prompt": "Hi there"}, headers=headers)
        assert response.status_code == 200
        assert '"text":"there"' in response.text
        assert client.post(url, json={"prompt": ""}, headers=headers).status_code == 422
        assert client.get("/health").json() == {"status": "ok"}


def test_nested_routers_dependencies_headers_and_cleanup():
    lifecycle = []

    def resource() -> Iterator[str]:
        lifecycle.append("open")
        try:
            yield "resource"
        finally:
            lifecycle.append("closed")

    def authorize(x_key: Annotated[str, Header()]) -> None:
        if x_key != "secret":
            raise HTTPException(403, "Denied")

    router = Router(
        requires=public_access, prefix="/inner", dependencies=[Depends(authorize)]
    )

    @router.get("/{name}", response_class=EventSourceResponse, operation_id="nested")
    async def events(
        name: str,
        resource: Annotated[str, Depends(resource)],
    ) -> AsyncIterator[Event]:
        assert lifecycle == ["open"]
        yield Event(value=f"{name}:{resource}")

    parent = APIRouter(prefix="/parent")
    parent.include_router(router)
    application = FastAPI()
    application.include_router(parent, prefix="/v1")
    with TestClient(application) as client:
        assert (
            client.get("/v1/parent/inner/a", headers={"x-key": "bad"}).status_code
            == 403
        )
        assert lifecycle == []
        response = client.get("/v1/parent/inner/a", headers={"x-key": "secret"})
        assert '"value":"a:resource"' in response.text
        assert lifecycle == ["open", "closed"]


def test_invalid_annotations_and_options_fail_at_registration():
    router = Router(requires=public_access)

    async def untyped():
        yield {}

    async def ambiguous() -> AsyncIterator[Any]:
        yield {}

    async def aliased_any() -> AsyncIterator[UntypedEvent]:
        yield {}

    async def coroutine() -> Event:
        return Event(value="bad")

    for endpoint in (untyped, ambiguous, aliased_any, coroutine):
        with pytest.raises(ConfigurationError):
            router.get("/bad", response_class=EventSourceResponse)(endpoint)
    with pytest.raises(ConfigurationError, match="GET and POST"):
        router.api_route("/bad", methods=["DELETE"], response_class=EventSourceResponse)
    with pytest.raises(ConfigurationError, match="GET and POST"):
        router.api_route("/bad", methods=[], response_class=EventSourceResponse)
    with pytest.raises(ConfigurationError, match="infer"):
        router.get("/bad", response_model=Event, response_class=EventSourceResponse)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("response_model_include", {"public"}),
        ("response_model_include", set()),
        ("response_model_exclude", {"secret"}),
        ("response_model_by_alias", False),
        ("response_model_exclude_none", True),
        ("response_model_exclude_unset", True),
        ("response_model_exclude_defaults", True),
    ],
)
def test_contract_changing_serialization_is_rejected(option, value):
    router = Router(requires=public_access)

    async def events() -> AsyncIterator[ContractEvent]:
        yield ContractEvent(**{"external-value": "ok", "secret": "s", "nullable": None})

    with pytest.raises(ConfigurationError, match=option):
        router.get("/events", response_class=EventSourceResponse, **{option: value})(
            events
        )
    assert router.routes == []


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_noop_serialization_preserves_wire_contract_and_generated_model(
    tmp_path, method
):
    router = Router(requires=public_access)

    @router.api_route(
        "/events",
        methods=[method],
        response_class=EventSourceResponse,
        operation_id="events",
        response_model_include=None,
        response_model_exclude=set(),
        response_model_by_alias=True,
        response_model_exclude_none=False,
        response_model_exclude_unset=False,
        response_model_exclude_defaults=False,
        status_code=201,
        tags=["contract"],
        responses={201: {"headers": {"x-contract": {"schema": {"type": "string"}}}}},
    )
    async def events() -> AsyncIterator[ContractEvent]:
        yield ContractEvent(**{"external-value": "ok", "secret": "s", "nullable": None})

    application = Composition(
        features=[Feature(name="events", routers=[router])]
    ).build(FastAPI())
    contract = build_ir(export_schema(application))
    with TestClient(application) as client:
        response = client.request(method, "/events")
    assert response.status_code == 201
    data = json.loads(
        next(
            line[6:] for line in response.text.splitlines() if line.startswith("data: ")
        )
    )
    assert data == {"external-value": "ok", "secret": "s", "nullable": None}
    with load_models(tmp_path, generate_python(contract)) as models:
        parsed = TypeAdapter(models.ContractEvent).validate_python(data)
        assert parsed.model_dump(by_alias=True) == data


async def disconnect_after_first_event(
    application: FastAPI, *, sending: asyncio.Event
) -> None:
    sent = asyncio.Event()
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await sent.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and b"data:" in message.get(
            "body", b""
        ):
            sent.set()
            await sending.wait()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/events",
        "raw_path": b"/events",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 1000),
        "server": ("localhost", 80),
    }
    async with asyncio.timeout(2):
        await application(scope, receive, send)
    assert sent.is_set()


async def test_disconnect_records_one_aborted_stream(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = Router(requires=public_access, namespace="session")

    @router.get("/events", response_class=EventSourceResponse)
    async def watch() -> AsyncIterator[Event]:
        yield Event(value="first")
        await asyncio.Event().wait()

    application = Composition(
        service="stream",
        features=[Feature(name="session", routers=[router])],
        logging=Logging(),
    ).build(FastAPI())
    writable = asyncio.Event()
    writable.set()
    async with application.router.lifespan_context(application):
        await disconnect_after_first_event(application, sending=writable)

    stream, access = map(json.loads, capsys.readouterr().err.splitlines())
    assert stream["event"] == "sse.stream.aborted"
    assert access["event"] == "http.request.aborted"
    assert stream["request_id"] == access["request_id"]
    assert stream["outcome"] == access["outcome"] == "aborted"
    assert stream["status"] == access["status"] == 200


async def test_disconnect_closes_generator_and_request_dependencies():
    order: list[str] = []

    async def resource() -> AsyncIterator[str]:
        yield "connection"
        order.append("dependency_closed")

    router = Router(requires=public_access)

    @router.get("/events", response_class=EventSourceResponse)
    async def events(
        resource: Annotated[str, Depends(resource)],
    ) -> AsyncIterator[Event]:
        try:
            yield Event(value=resource)
            await asyncio.Event().wait()
        finally:
            order.append("handler_finally")

    application = FastAPI()
    application.include_router(router)
    writable = asyncio.Event()
    writable.set()
    await disconnect_after_first_event(application, sending=writable)
    assert order == ["handler_finally", "dependency_closed"]


@pytest.mark.parametrize("asynchronous", [True, False])
async def test_disconnect_at_a_yield_closes_the_generator_before_its_dependencies(
    asynchronous: bool,
):
    order: list[str] = []

    async def resource() -> AsyncIterator[str]:
        try:
            yield "connection"
        finally:
            order.append("dependency_closed")

    def events(resource: Annotated[str, Depends(resource)]) -> Iterator[Event]:
        try:
            while True:
                yield Event(value=resource)
        finally:
            order.append("handler_finally")

    async def async_events(
        resource: Annotated[str, Depends(resource)],
    ) -> AsyncIterator[Event]:
        with closing(events(resource)) as source:
            for event in source:
                yield event

    router = Router(requires=public_access)
    router.get("/events", response_class=EventSourceResponse)(
        async_events if asynchronous else events
    )
    application = FastAPI()
    application.include_router(router)
    with suppress(ExceptionGroup):
        await disconnect_after_first_event(application, sending=asyncio.Event())
    assert order == ["handler_finally", "dependency_closed"]
