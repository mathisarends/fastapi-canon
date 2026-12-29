from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.testclient import TestClient

from fastapi_canon import Composition, Event, Router
from fastapi_canon.codegen.openapi import ContractError, export_schema
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.sse.codegen import build_ir
from tests.fixtures.sse import generated_python as sdk
from tests.fixtures.sse.models_app import DoneEvent, app


def test_business_schema_and_control_events_are_separate() -> None:
    document = export_schema(app)
    operation = document["paths"]["/updates"]["get"]
    profile = operation["x-canon-stream"]
    assert profile["envelope"] is True
    payload = profile["businessItemSchema"]["properties"]["data"]["contentSchema"]
    assert payload == {"$ref": "#/components/schemas/RunUpdate"}
    schema = document["components"]["schemas"]["RunUpdate"]
    assert schema["discriminator"]["propertyName"] == "type"
    assert set(schema["discriminator"]["mapping"]) == {"token.delta", "run.failed"}
    assert {op.operation_id: op.envelope for op in build_ir(document).operations} == {
        "runs.end": True,
        "runs.events": True,
        "nested_events": False,
    }
    profile["envelope"] = "true"
    with pytest.raises(ContractError, match="profile"):
        build_ir(document)


def test_envelope_wire_keeps_metadata_outside_json() -> None:
    with TestClient(app) as client:
        response = client.get("/updates")
        assert response.status_code == 200
        assert response.text.replace("\r\n", "\n").split("\n\n") == [
            'event: token.delta\ndata: {"type":"token.delta","token-text":"one"}\nid: shard:7 /opaque==',
            'event: token.delta\ndata: {"type":"token.delta","token-text":"one"}\nid: ',
            'event: run.failed\ndata: {"type":"run.failed","reason":"no quota"}',
            "event: canon.complete\ndata: {}",
            "",
        ]


async def test_python_client_does_not_inherit_ids_or_conflate_eof_with_completion() -> (
    None
):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                'id: orphan\n\nid: 9\ndata: {"type":"future"}\n\n'
                'id: bad\x00id\nevent: token.delta\ndata: {"type":"token.delta","token-text":"ok"}\n\n'
            ),
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http,
        sdk.Client("http://test", http_client=http) as client,
    ):
        events = client.runs.events(options=sdk.RequestOptions(unknown_events="ignore"))
        event = await anext(events)
        assert event.id is None and event.event == "token.delta"
        assert isinstance(event.data, sdk.runs.TokenDelta)
        assert event.data.token_text == "ok"
        with pytest.raises(sdk.TransportError, match=r"canon\.complete"):
            await anext(events)


def test_reject_bare_and_ambiguous_envelopes() -> None:
    router = Router()
    with pytest.raises(ConfigurationError, match="concrete"):

        @router.get("/any", response_class=EventSourceResponse)
        async def untyped() -> AsyncIterator[Event[Any]]:
            yield Event(data=1)

    with pytest.raises(ConfigurationError, match="concrete"):

        @router.get("/mixed", response_class=EventSourceResponse)
        async def mixed() -> AsyncIterator[Event[str] | int]:
            yield 1


@pytest.mark.parametrize(
    ("name", "position"),
    [("canon.complete", "7"), ("x\ny", None), ("valid", "bad\x00id")],
)
def test_bad_envelope_metadata_ends_with_problem(
    name: str, position: str | None
) -> None:
    router = Router()

    @router.get("/events", response_class=EventSourceResponse)
    def events() -> Iterator[Event[DoneEvent]]:
        yield Event(data=DoneEvent(type="done", count=2), event=name, id=position)

    application = FastAPI()
    application.include_router(router)
    Composition().build(application)
    with TestClient(application) as client:
        response = client.get("/events")
        assert "event: canon.problem" in response.text
        assert "event: canon.complete" not in response.text


def test_generic_alias_preserves_event_metadata_and_payload_schema() -> None:
    type Frame[T] = Event[T]
    router = Router()

    @router.get("/events", response_class=EventSourceResponse)
    async def events() -> AsyncIterator[Frame[DoneEvent]]:
        yield Event(data=DoneEvent(type="done", count=4), event="done", id="17")

    application = FastAPI()
    application.include_router(router)
    Composition().build(application)
    with TestClient(application) as client:
        response = client.get("/events")
    assert response.text.replace("\r\n", "\n").split("\n\n")[0] == (
        'event: done\ndata: {"type":"done","count":4}\nid: 17'
    )
    document = export_schema(application)
    profile = document["paths"]["/events"]["get"]["x-canon-stream"]
    assert profile["businessItemSchema"]["properties"]["data"]["contentSchema"] == {
        "$ref": "#/components/schemas/DoneEvent"
    }
    assert build_ir(document).operations[0].envelope


def test_alias_and_raw_frames_share_the_declared_business_schema() -> None:
    type Snapshot = Event[DoneEvent]
    router = Router()

    @router.get("/events", response_class=EventSourceResponse)
    def events() -> Iterator[Snapshot | ServerSentEvent]:
        yield ServerSentEvent(data=DoneEvent(type="done", count=4), id="start")
        yield Event(data=DoneEvent(type="done", count=5))

    application = FastAPI()
    application.include_router(router)
    Composition().build(application)
    with TestClient(application) as client:
        response = client.get("/events")
        assert "id: start" in response.text
        assert response.text.count("data: ") == 3
        assert "event: canon.complete" in response.text
        assert application.openapi()["paths"]["/events"]["get"]["x-canon-stream"][
            "envelope"
        ]
