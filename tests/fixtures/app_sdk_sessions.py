from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Router, WebSocket, public


class Chunk(BaseModel):
    data: str


tabs = Router(requires=public, namespace="terminal.tabs")
terminal = Router(
    namespace="terminal",
    websocket=WebSocket("/terminal", requires=public, session=True),
    include=[tabs],
)


@terminal.ws.method(requires=public, summary="Echo input back to the session.")
async def write(data: str) -> str:
    return data


@terminal.ws.stream(requires=public)
async def output() -> AsyncIterator[Chunk]:
    yield Chunk(data="$ ")


@tabs.ws.method()
async def count() -> int:
    return 1


jobs = Router(requires=public, namespace="jobs")


@jobs.ws.method(name="list")
async def list_jobs() -> list[str]:
    return ["build"]


@jobs.ws.stream()
async def updates(prefix: str = "") -> AsyncIterator[Chunk]:
    yield Chunk(data=f"{prefix}build")


router = Router(requires=public)


@jobs.get("/jobs/signal")
async def signal() -> str:
    return "ready"


@router.get("/health", tags=["service"])
async def health() -> str:
    return "available"


@router.get("/ticks", response_class=EventSourceResponse, tags=["service"])
async def ticks() -> AsyncIterator[Chunk]:
    yield Chunk(data="tick")


@router.ws.method()
async def ping() -> str:
    return "pong"


@router.get("/terminal/history", operation_id="terminal.history")
async def history() -> list[str]:
    return ["ls"]


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="terminal", routers=[router, terminal, jobs])],
).build(FastAPI(title="Terminal"))
