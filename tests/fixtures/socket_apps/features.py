from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Application,
    Feature,
    Router,
    WebSocket,
)


class StatusResult(BaseModel):
    status: str


class ProfileResult(BaseModel):
    name: str


system = Router(namespace="system")
account = Router(namespace="account")


@system.ws.method()
async def status() -> StatusResult:
    return StatusResult(status="ready")


@account.ws.method(summary="Return the current profile.")
async def profile() -> ProfileResult:
    return ProfileResult(name="Mathis")


app = Application(
    features=[Feature(name="service", routers=[system, account])],
    websocket=WebSocket(version=2),
).build(FastAPI(title="Service"))
