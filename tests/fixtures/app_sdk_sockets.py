from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from fastapi import FastAPI, Query

from fastapi_canon import Composition, Feature, Inject, Router, gate
from fastapi_canon.websockets import Socket, SocketProtocol

router = Router(namespace="sessions")


class Tone(StrEnum):
    PLAIN = "plain"
    ASKING = "asking"


@dataclass(frozen=True)
class Voice:
    loud: bool
    tone: Tone


@gate()
def voice(
    *,
    loud: Annotated[bool, Query()] = False,
    tone: Annotated[Tone, Query()] = Tone.PLAIN,
) -> Voice:
    return Voice(loud, tone)


@router.socket(
    "/sessions/{room}",
    protocol=SocketProtocol(name="demo"),
    subprotocol="demo.v1",
    requires=voice,
)
async def chat(room: str, socket: Inject[Socket], voice: Inject[Voice]) -> None:
    greeting = f"{room}?" if voice.tone is Tone.ASKING else room
    await socket.send(greeting.upper() if voice.loud else greeting)
    async for message in socket:
        await socket.send(message)


sessions = Feature(name="sessions", routers=[router])
app = Composition(features=[sessions]).build(FastAPI())


stream = Router(namespace="screen")


class ImageMode(StrEnum):
    JPEG = "jpeg"
    PNG = "png"


@dataclass(frozen=True)
class Snapshot:
    mode: ImageMode
    tags: list[str]
    width: int
    kind: str


@gate()
def snapshot(
    mode: Annotated[ImageMode, Query()] = ImageMode.JPEG,
    tags: Annotated[list[str] | None, Query(alias="frameTag")] = None,
    width: Annotated[int, Query(alias="max-width")] = 640,
    kind: Annotated[str, Query(alias="class")] = "live",
) -> Snapshot:
    return Snapshot(mode, tags or [], width, kind)


@stream.stream("/snapshots/{room}", requires=snapshot)
async def snapshots(room: str, snapshot: Inject[Snapshot]) -> AsyncIterator[bytes]:
    yield room.encode()
    yield ",".join((snapshot.mode, *snapshot.tags)).encode()
    yield f"{snapshot.width},{snapshot.kind}".encode()


screen = Feature(name="screen", routers=[stream])
mixed = Composition(features=[sessions, screen]).build(FastAPI())
