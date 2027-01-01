from collections.abc import AsyncIterator
from typing import Annotated, Any

import pytest
from fastapi import Depends
from pydantic import BaseModel

from fastapi_canon import Router
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.server import WebSocketServer
from tests.fixtures.websocket_calls import group_of


class Greeting(BaseModel):
    text: str


def current_user() -> int:
    return 1


type CurrentUser = Annotated[int, Depends(current_user)]


def _request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


async def test_named_parameters_are_the_params_object() -> None:
    router = Router(namespace="greeting")

    @router.ws.method()
    async def say(name: str, times: int = 1) -> str:
        return " ".join([f"Hello, {name}"] * times)

    server = WebSocketServer.from_protocol(group_of(router).freeze())
    assert (await server.handle(_request("greeting.say", {"name": "Ada"}))).result == (
        "Hello, Ada"
    )
    repeated = await server.handle(
        _request("greeting.say", {"name": "Ada", "times": 2})
    )
    assert repeated.result == "Hello, Ada Hello, Ada"
    rejected = await server.handle(_request("greeting.say", {"name": "Ada", "x": 1}))
    assert rejected.error.code == -32602
    params = group_of(router).freeze().methods[0].params
    assert params is not None
    assert params.__name__ == "GreetingSayParams"


async def test_a_single_model_parameter_is_the_whole_params_object() -> None:
    router = Router(namespace="greeting")

    @router.ws.method()
    async def echo(greeting: Greeting) -> Greeting:
        return greeting

    @router.ws.method()
    async def wrap(greeting: Greeting, *, loud: bool = False) -> str:
        return greeting.text.upper() if loud else greeting.text

    server = WebSocketServer.from_protocol(group_of(router).freeze())
    echoed = await server.handle(_request("greeting.echo", {"text": "hi"}))
    assert echoed.result == Greeting(text="hi")
    wrapped = await server.handle(
        _request("greeting.wrap", {"greeting": {"text": "hi"}, "loud": True})
    )
    assert wrapped.result == "HI"


async def test_message_streams_take_named_parameters() -> None:
    router = Router(namespace="counter")

    @router.ws.stream()
    async def count(limit: int) -> AsyncIterator[int]:
        for value in range(limit):
            yield value

    stream = group_of(router).freeze().subscriptions[0]
    assert stream.params is not None
    assert set(stream.params.model_json_schema()["properties"]) == {"limit"}
    assert stream.params_fields == ("limit",)


def test_parameters_must_be_passable_by_name() -> None:
    router = Router(namespace="greeting")

    @router.ws.method()
    async def say(name: str, /) -> str:
        return name

    with pytest.raises(ProtocolDefinitionError, match="passable by name"):
        group_of(router).freeze()


def test_methods_reject_depends_instead_of_asking_the_client() -> None:
    annotated = Router(namespace="annotated")
    default = Router(namespace="default")

    @annotated.ws.method()
    async def whoami(user: CurrentUser) -> int:
        return user

    @default.ws.method()
    async def me(user: int = Depends(current_user)) -> int:
        return user

    for router in (annotated, default):
        with pytest.raises(ProtocolDefinitionError, match="'user' uses Depends"):
            group_of(router).freeze()


def test_message_streams_reject_depends_instead_of_asking_the_client() -> None:
    router = Router(namespace="counter")

    async def count(user: Annotated[int, Depends(current_user)]) -> AsyncIterator[int]:
        yield user

    with pytest.raises(ProtocolDefinitionError, match="'user' uses Depends"):
        router.ws.stream()(count)
