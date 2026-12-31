import asyncio
import shutil
from collections.abc import AsyncIterator
from enum import StrEnum
from pathlib import Path
from typing import Literal

import pytest
from pydantic import BaseModel

import fastapi_canon.websockets.connection as connection_module
from fastapi_canon import Error, Inject, Router
from fastapi_canon.cli import main
from fastapi_canon.websockets.protocol import ServiceProtocol
from tests.fixtures.websocket_calls import group_of


class GreetingMethod(StrEnum):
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


class UnknownGreetingError(Exception):
    pass


UNKNOWN_GREETING = Error(
    error=UnknownGreetingError, status=404, code="unknown_greeting", detail=str
)


greeting_router = Router(namespace="greeting")


class GreetingState:
    def __init__(self) -> None:
        self.greeted: list[str] = []


@greeting_router.ws.method(name="say", summary="Greet someone by name.")
async def say(
    params: SayParams,
    state: Inject[GreetingState],
) -> SayResult:
    state.greeted.append(params.name)
    return SayResult(text=f"Hello, {params.name}!")


@greeting_router.ws.method(
    name="forget", raises=(UNKNOWN_GREETING,), summary="Forget a greeted name."
)
async def forget(
    params: ForgetParams,
    state: Inject[GreetingState],
) -> None:
    if params.name not in state.greeted:
        raise UnknownGreetingError(f"Unknown greeting: {params.name}")
    state.greeted.remove(params.name)


@greeting_router.ws.method(name="greeted", summary="List everyone greeted so far.")
async def greeted_names(
    state: Inject[GreetingState],
) -> GreetedResult:
    return GreetedResult(names=list(state.greeted))


@greeting_router.ws.method(name="clear", summary="Forget everyone.")
async def clear(state: Inject[GreetingState]) -> None:
    state.greeted.clear()


@greeting_router.ws.stream(
    name="changed",
    summary="Publish a greeting change.",
)
async def greeting_changed() -> AsyncIterator[GreetingUpdate]:
    if False:
        yield GreetingSaid(text="")


greeting_protocol = group_of(greeting_router).protocol
greeting_app = greeting_router


@pytest.fixture
def protocol() -> ServiceProtocol:
    return greeting_protocol


@pytest.fixture
def handler() -> GreetingState:
    return GreetingState()


class Timer:
    def __init__(self, timestamp, callback):
        self.timestamp = timestamp
        self.callback = callback
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def expiry_clock(monkeypatch):
    timers = asyncio.Queue()

    def schedule(timestamp, callback):
        timer = Timer(timestamp, callback)
        timers.put_nowait(timer)
        return timer

    # smelt: ignore-next[tests/private-access] -- fires expiry on demand
    monkeypatch.setattr(connection_module, "_schedule_expiry", schedule)
    return timers


@pytest.fixture(scope="session")
def socket_clients(tmp_path_factory: pytest.TempPathFactory) -> Path:
    source = Path(__file__).parents[2] / "fixtures/socket_apps"
    root = tmp_path_factory.mktemp("socket_clients")
    for name in ("generated_clients", "socket_protocol", "typed_socket"):
        project = shutil.copytree(
            source / name,
            root / name,
            ignore=shutil.ignore_patterns("python", "typescript", "__pycache__"),
        )
        config = project / "fastapi-canon.toml"
        assert main(["generate", "--config", str(config), "--offline"]) == 0
    return root
