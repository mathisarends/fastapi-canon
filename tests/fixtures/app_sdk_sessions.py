from collections.abc import AsyncIterator

from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Router, WebSocket, WebSocketNamespace


class Chunk(BaseModel):
    data: str


terminal = WebSocketNamespace("terminal", connection="dedicated")
tabs = terminal.namespace("tabs")


@terminal.method(summary="Echo input back to the session.")
async def write(data: str) -> str:
    return data


@terminal.stream()
async def output() -> AsyncIterator[Chunk]:
    yield Chunk(data="$ ")


@tabs.method()
async def count() -> int:
    return 1


jobs = WebSocketNamespace("jobs")


@jobs.method("list")
async def list_jobs() -> list[str]:
    return ["build"]


@jobs.stream()
async def updates(prefix: str = "") -> AsyncIterator[Chunk]:
    yield Chunk(data=f"{prefix}build")


router = Router()


@router.get("/terminal/history", operation_id="terminal.history")
async def history() -> list[str]:
    return ["ls"]


websocket = WebSocket("/ws", namespaces=[terminal, jobs])
app = Composition(
    features=[Feature(name="terminal", routers=[router], sockets=[websocket])]
).build(FastAPI(title="Terminal"))
