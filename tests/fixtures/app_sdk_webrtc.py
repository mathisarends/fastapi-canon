from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import FastAPI, Query

from fastapi_canon import Composition, Feature
from fastapi_canon.integrations.webrtc import Peer, webrtc


@webrtc("/sessions/{session_id}/video", offerer="browser", video="sendonly")
async def video(session_id: str) -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


@webrtc("/cameras/{camera_id}", video="sendrecv")
async def watch(
    camera_id: int,
    quality: Literal["sd", "hd"],
    tags: Annotated[list[str] | None, Query(alias="tag")] = None,
) -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


@webrtc("/radio", audio="sendonly")
async def listen() -> AsyncIterator[Peer]:
    for peer in tuple[Peer, ...]():
        yield peer


app = Composition(
    prefix="/api/v1",
    features=[
        Feature(name="sessions", webrtc=[video]),
        Feature(name="cameras", webrtc=[watch, listen]),
    ],
).build(FastAPI())
