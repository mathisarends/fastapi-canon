from collections.abc import AsyncIterator

from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import APIRouter, Composition, Feature
from fastapi_canon.integrations.websockets import RpcChannel


class Chunk(BaseModel):
    data: str


# Clients open one connection per terminal session for its operations.
terminal = RpcChannel(namespace="terminal", connection="dedicated")
tabs = terminal.child("tabs")


@terminal.method()
async def write(data: str) -> str:
    """Echo input back to the session."""
    return data


@terminal.stream()
async def output() -> AsyncIterator[Chunk]:
    yield Chunk(data="$ ")


@tabs.method()
async def count() -> int:
    return 1


jobs = RpcChannel(namespace="jobs")


@jobs.method("list")
async def list_jobs() -> list[str]:
    return ["build"]


@jobs.stream()
async def updates(prefix: str = "") -> AsyncIterator[Chunk]:
    yield Chunk(data=f"{prefix}build")


rpc = RpcChannel()
rpc.include_channel(terminal)
rpc.include_channel(jobs)
router = APIRouter()
router.include_channel(rpc, path="/rpc")


@router.get("/terminal/history", operation_id="terminal.history")
async def history() -> list[str]:
    return ["ls"]


app = Composition(features=[Feature(name="terminal", routers=[router])]).build(
    FastAPI(title="Terminal")
)
