import asyncio
from collections.abc import AsyncIterator, Callable
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel

from fastapi_canon import Router
from fastapi_canon.websockets.codegen import PythonClientOptions
from fastapi_canon.websockets.openrpc import render_openrpc
from fastapi_canon.websockets.server import WebSocketServer
from tests.fixtures.contracts import WEBSOCKET_SERVER
from tests.fixtures.websocket_calls import group_of, server_for
from tests.fixtures.websocket_runtime import write_python_runtime
from tests.unit.websockets.conftest import GreetingState, greeting_app


class LoopbackTransport:
    def __init__(
        self,
        server: WebSocketServer,
        remote_error: Callable[..., Exception],
    ) -> None:
        self._server = server
        self._remote_error = remote_error
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._next_id = 0
        self.closed = False

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        metadata=None,
    ) -> Any:
        if method == "greeting.changed.open":
            return {"streamId": "changes"}
        if method == "greeting.changed.cancel":
            return None
        self._next_id += 1
        request: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": method,
        }
        if params is not None:
            request["params"] = params
        response = await self._server.handle(request)
        assert response is not None
        payload = response.model_dump(mode="json")
        if "error" in payload:
            websocket_error = payload["error"]
            data = websocket_error["data"]
            raise self._remote_error(
                websocket_error["code"],
                data.get("code", ""),
                websocket_error["message"],
                data.get("details"),
                data.get("problem"),
            )
        return payload["result"]

    def publish(self, message: dict[str, Any]) -> None:
        self._queue.put_nowait(message)

    async def stream_messages(self) -> AsyncIterator[dict[str, Any]]:
        while (message := await self._queue.get()) is not None:
            yield message

    async def aclose(self) -> None:
        self.closed = True
        self._queue.put_nowait(None)


@pytest.fixture
def transport(
    handler: GreetingState,
    generated_client: ModuleType,
) -> LoopbackTransport:

    server = server_for(greeting_app, handler)
    errors = import_module(f"{generated_client.__name__}.errors")
    return LoopbackTransport(server, errors.error_from_response)


async def test_a_generated_call_reaches_the_handler_and_returns_a_model(
    generated_client: ModuleType,
    transport: LoopbackTransport,
    handler: GreetingState,
) -> None:
    client = generated_client.GreetingClient(transport)

    result = await client.greeting.say(name="Mathis")

    assert result.text == "Hello, Mathis!"
    assert type(result).__name__ == "SayResult"
    assert handler.greeted == ["Mathis"]


async def test_generated_client_uses_validation_aliases_on_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Review(BaseModel):
        name: str = Field(
            validation_alias="inputName", serialization_alias="outputName"
        )

    class Pagination(BaseModel):
        model_config = ConfigDict(validate_by_alias=False, validate_by_name=True)
        limit: int = Field(alias="maxItems")

    router = Router(namespace="tasks")

    default_page = Pagination(limit=10)

    @router.ws.method()
    async def page(filters: Pagination = default_page) -> int:
        limit = filters.limit
        filters.limit += 1
        return limit

    @router.ws.method()
    async def get(task_id: Annotated[int, Field(validation_alias="taskId")]) -> int:
        return task_id

    @router.ws.method()
    async def echo(review: Review) -> list[Review]:
        return [review]

    protocol = group_of(router).freeze()
    document = render_openrpc(
        protocol, title="Aliases", connections=(WEBSOCKET_SERVER,)
    )
    package = "alias_roundtrip_client"
    write_python_runtime(
        document,
        tmp_path / package,
        PythonClientOptions(package=package, client_name="AliasClient"),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    generated = import_module(f"{package}.websocket")
    errors = import_module(f"{package}.websocket.errors")
    transport = LoopbackTransport(
        WebSocketServer.from_protocol(protocol), errors.error_from_response
    )

    async with asyncio.timeout(5), generated.AliasClient(transport) as client:
        assert await client.tasks.page() == 10
        assert await client.tasks.page(limit=25) == 25
        assert default_page.limit == 10
        assert await client.tasks.get(task_id=42) == 42
        (review,) = await client.tasks.echo(input_name="Ada")
        assert review.output_name == "Ada"


async def test_generated_websocket_preserves_open_models_and_aliased_union_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Added(BaseModel):
        event_type: Literal["added"] = Field(alias="eventType")

    class Removed(BaseModel):
        event_type: Literal["removed"] = Field(alias="eventType")

    class Update(BaseModel):
        model_config = ConfigDict(extra="allow")
        event: Annotated[Added | Removed, Field(discriminator="event_type")]
        owner: str = Field(alias="self")
        configuration: str = Field(alias="modelConfig")
        values: list[int]

    class Counts(RootModel[dict[str, int]]):
        pass

    tasks = Router(namespace="tasks")

    @tasks.ws.method()
    async def echo(update: Update) -> Update:
        return update

    @tasks.ws.method()
    async def totals(counts: Counts) -> Counts:
        return counts

    protocol = group_of(tasks).freeze()
    package = "open_models_client"
    write_python_runtime(
        render_openrpc(protocol, title="Tasks", connections=(WEBSOCKET_SERVER,)),
        tmp_path / package,
        PythonClientOptions(package=package, client_name="TasksClient"),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    generated = import_module(f"{package}.websocket")
    errors = import_module(f"{package}.websocket.errors")
    transport = LoopbackTransport(
        WebSocketServer.from_protocol(protocol), errors.error_from_response
    )
    async with asyncio.timeout(5), generated.TasksClient(transport) as client:
        observed = await client.tasks.echo(
            event=generated.Added(event_type="added"),
            self="Ada",
            model_config="default",
            values=[2, 3],
            revision=7,
        )
        assert observed.model_dump(by_alias=True) == {
            "event": {"eventType": "added"},
            "self": "Ada",
            "modelConfig": "default",
            "values": [2, 3],
            "revision": 7,
        }
        counts = await client.tasks.totals(apples=5)
        assert counts.model_dump() == {"apples": 5}


async def test_generated_request_envelope_keeps_a_same_named_params_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class CreateRequest(BaseModel):
        title: str

    router = Router(namespace="tasks")

    @router.ws.method()
    async def create(request: CreateRequest) -> str:
        return request.title

    protocol = group_of(router).freeze()
    document = render_openrpc(protocol, title="Tasks", connections=(WEBSOCKET_SERVER,))
    package = "request_collision_client"
    write_python_runtime(
        document,
        tmp_path / package,
        PythonClientOptions(package=package, client_name="TasksClient"),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    generated = import_module(f"{package}.websocket")
    errors = import_module(f"{package}.websocket.errors")
    transport = LoopbackTransport(
        WebSocketServer.from_protocol(protocol), errors.error_from_response
    )

    async with asyncio.timeout(5), generated.TasksClient(transport) as client:
        assert await client.tasks.create(title="Ada") == "Ada"

    method = document["methods"][0]
    schemas = document["components"]["schemas"]
    request = schemas[method["x-canon-request-schema"]["$ref"].rsplit("/", 1)[1]]
    assert request["properties"]["params"] == {
        "$ref": "#/components/schemas/CreateRequest"
    }
    assert schemas["CreateRequest"]["required"] == ["title"]


async def test_a_call_without_a_result_returns_none(
    generated_client: ModuleType,
    transport: LoopbackTransport,
    handler: GreetingState,
) -> None:
    client = generated_client.GreetingClient(transport)
    await client.greeting.say(name="Mathis")

    assert await client.greeting.forget(name="Mathis") is None
    assert handler.greeted == []


async def test_a_declared_failure_surfaces_as_a_typed_problem(
    generated_client: ModuleType,
    transport: LoopbackTransport,
) -> None:
    client = generated_client.GreetingClient(transport)

    with pytest.raises(generated_client.UnknownGreetingError) as error:
        await client.greeting.forget(name="nobody")

    assert isinstance(error.value, generated_client.ProblemError)
    assert error.value.problem.code == "unknown_greeting"
    assert error.value.problem.title == "Unknown greeting"
    assert error.value.problem.detail == "Unknown greeting: nobody"


async def test_stream_messages_are_parsed_into_typed_payloads(
    generated_client: ModuleType,
    transport: LoopbackTransport,
) -> None:
    client = generated_client.GreetingClient(transport)
    transport.publish(
        {
            "jsonrpc": "2.0",
            "method": "greeting.changed",
            "params": {
                "streamId": "changes",
                "payload": {"type": "greeting.said", "text": "Hello!"},
            },
        }
    )

    async with client, client.greeting.changed() as updates:
        update = await anext(updates)

    assert update.text == "Hello!"
    assert type(update).__name__ == "GreetingSaid"


async def test_the_client_closes_its_transport(
    generated_client: ModuleType,
    transport: LoopbackTransport,
) -> None:
    async with generated_client.GreetingClient(
        transport, close_transport=True
    ) as client:
        await client.greeting.say(name="Mathis")

    assert transport.closed


@pytest.mark.parametrize(
    "transport_options", [{}, {"close_transport": False}], ids=["default", "explicit"]
)
async def test_aclose_is_idempotent_and_borrows_a_shared_transport_by_default(
    generated_client: ModuleType,
    transport: LoopbackTransport,
    transport_options: dict[str, bool],
) -> None:
    client = generated_client.GreetingClient.with_transports(
        transport, **transport_options
    )
    assert not hasattr(client, "close")
    await client.aclose()
    await client.aclose()

    assert client.closed.done()
    assert not transport.closed
    async with generated_client.GreetingClient(transport) as other:
        await other.greeting.say(name="Mathis")
    assert not transport.closed


async def test_a_call_without_params_takes_no_arguments(
    generated_client: ModuleType,
    transport: LoopbackTransport,
) -> None:
    client = generated_client.GreetingClient(transport)
    await client.greeting.say(name="Mathis")

    greeted = await client.greeting.greeted()

    assert greeted.names == ["Mathis"]


async def test_a_call_without_params_or_result_returns_none(
    generated_client: ModuleType,
    transport: LoopbackTransport,
    handler: GreetingState,
) -> None:
    client = generated_client.GreetingClient(transport)
    await client.greeting.say(name="Mathis")

    assert await client.greeting.clear() is None
    assert handler.greeted == []
