from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, FastAPI

from fastapi_canon import BinaryBody, Composition, Feature, Router, WebSocket, public

received: list[str] = []
router = Router(requires=public, namespace="jobs")
native = APIRouter()


@router.post("/start")
async def start() -> None:
    received.append("start")


@router.put("/upload")
async def upload(
    chunks: Annotated[AsyncIterator[bytes], BinaryBody("application/octet-stream")],
) -> None:
    received.append(b"".join([chunk async for chunk in chunks]).decode())


class Resume:
    async def __call__(self) -> None:
        received.append("resume")


router.post("/resume", name="resume")(Resume())


@router.delete("/cancel", status_code=204)
async def cancel() -> None:
    received.append("cancel")


@router.get("/current")
async def current() -> str | None:
    return None


@router.ws.method()
async def stop() -> None:
    received.append("stop")


@native.post("/native")
async def untouched() -> None: ...


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="jobs", routers=[Router(include=[router, native])])],
).build(FastAPI())
