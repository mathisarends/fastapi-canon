from collections.abc import AsyncIterator
from typing import Literal

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Router, WebSocket, public


class Cat(BaseModel):
    type: Literal["cat"] = "cat"
    value: int = 3


class Dog(BaseModel):
    type: Literal["dog"] = "dog"
    value: int = 3


class Envelope(BaseModel):
    animal: Cat | Dog
    pack: list[Cat] | list[Dog] = []


class SocketCat(Cat):
    pass


class SocketDog(Dog):
    pass


class SocketEnvelope(BaseModel):
    animal: SocketCat | SocketDog
    pack: list[SocketCat] | list[SocketDog] = []


class Payload(BaseModel):
    type: Literal["payload"] = "payload"
    retries: int = 3
    data: str | None = "empty"


router = Router(requires=public, namespace="animals")


def _names(envelope: Envelope | SocketEnvelope) -> list[str]:
    return [type(item).__name__ for item in (envelope.animal, *envelope.pack)]


@router.put("/animal")
async def adopt(envelope: Envelope) -> list[str]:
    return _names(envelope)


@router.post("/animal/events", response_class=EventSourceResponse)
async def adopted(envelope: Envelope) -> AsyncIterator[list[str]]:
    yield _names(envelope)


@router.ws.method()
async def register(envelope: SocketEnvelope, limit: int = 1) -> list[str]:
    return _names(envelope)[: limit + 1]


@router.socket("/animal/socket")
async def shelter(message: SocketEnvelope) -> list[str]:
    return _names(message)


@router.socket("/payload/socket")
async def inspect(message: Payload) -> list[str]:
    return [message.model_dump_json(exclude_unset=True)]


app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="animals", routers=[router])],
).build(FastAPI())
