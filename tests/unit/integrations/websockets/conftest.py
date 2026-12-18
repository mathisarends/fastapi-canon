from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Literal, cast

import pytest
from fastapi_canon import Inject
from fastapi_canon.integrations.websockets import (
    RpcError,
    RpcProtocol,
    WebSocketChannel,
)
from pydantic import BaseModel


class GreetingRpcMethod(StrEnum):
    SAY = "greeting.say"
    FORGET = "greeting.forget"
    GREETED = "greeting.greeted"
    CLEAR = "greeting.clear"


class SayParams(BaseModel):
    name: str


class SayResult(BaseModel):
    text: str


class ForgetParams(BaseModel):
    name: str


class GreetedResult(BaseModel):
    names: list[str]


class GreetingSaid(BaseModel):
    type: Literal["greeting.said"] = "greeting.said"
    text: str


class GreetingForgotten(BaseModel):
    type: Literal["greeting.forgotten"] = "greeting.forgotten"
    name: str


type GreetingUpdate = GreetingSaid | GreetingForgotten


class UnknownGreetingError(RpcError):
    rpc_code = -32001
    message = "Unknown greeting"


greeting_channel = WebSocketChannel(namespace="greeting")


class GreetingState:
    def __init__(self) -> None:
        self.greeted: list[str] = []


@greeting_channel.method("say", summary="Greet someone by name.")
async def say(
    params: SayParams,
    state: Inject[GreetingState],
) -> SayResult:
    state.greeted.append(params.name)
    return SayResult(text=f"Hello, {params.name}!")


@greeting_channel.method(
    "forget", raises=(UnknownGreetingError,), summary="Forget a greeted name."
)
async def forget(
    params: ForgetParams,
    state: Inject[GreetingState],
) -> None:
    if params.name not in state.greeted:
        raise UnknownGreetingError(message=f"Unknown greeting: {params.name}")
    state.greeted.remove(params.name)


@greeting_channel.method("greeted", summary="List everyone greeted so far.")
async def greeted_names(
    state: Inject[GreetingState],
) -> GreetedResult:
    return GreetedResult(names=list(state.greeted))


@greeting_channel.method("clear", summary="Forget everyone.")
async def clear(state: Inject[GreetingState]) -> None:
    state.greeted.clear()


@greeting_channel.stream(
    "changed",
    summary="Publish a greeting change.",
)
async def greeting_changed() -> AsyncIterator[GreetingUpdate]:
    if False:
        yield GreetingSaid(text="")


greeting_protocol = greeting_channel.protocol
greeting_app = greeting_channel


@pytest.fixture
def protocol() -> RpcProtocol:
    return greeting_protocol


@pytest.fixture
def handler() -> GreetingState:
    return GreetingState()


class TestResolver:
    __test__ = False

    def __init__(self, *values: object) -> None:
        self.values = {type(value): value for value in values}

    async def resolve[DependencyT](
        self,
        dependency: type[DependencyT],
    ) -> DependencyT:
        return cast(DependencyT, self.values[dependency])
