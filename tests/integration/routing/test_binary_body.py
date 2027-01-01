import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Annotated

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from fastapi_canon import Application, BinaryBody, Feature, Router

type _Stream = Annotated[AsyncIterator[bytes], BinaryBody("video/webm")]


async def _buffered(video: Annotated[bytes, BinaryBody("video/webm")]) -> str:
    return video.hex()


async def _collected(video: _Stream) -> str:
    chunks = [chunk async for chunk in video]
    return b"".join(chunks).hex()


async def _extended(video: _Stream) -> str:
    data = bytearray()
    async for chunk in video:
        data.extend(chunk)
    return data.hex()


def _app(endpoint: Callable[..., object], *, on_router: bool) -> FastAPI:
    limit = {"max_body_size": 4}
    router = Router(namespace="parts", **(limit if on_router else {}))
    router.put("/part", name="append", **({} if on_router else limit))(endpoint)
    return Application(features=[Feature(name="parts", routers=[router])]).build(
        FastAPI()
    )


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def _answers(app: FastAPI) -> list[Response]:
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        return [
            await client.put("/part", content=content)
            for content in (
                b"",
                _chunks(b"12", b"34"),
                b"12345",
                _chunks(b"12", b"345"),
            )
        ]


@pytest.mark.parametrize("on_router", [False, True], ids=["route", "router"])
@pytest.mark.parametrize("streamed", [_collected, _extended])
async def test_buffered_body_answers_like_a_joined_stream(
    streamed: Callable[..., object], on_router: bool
) -> None:
    before = _app(streamed, on_router=on_router)
    after = _app(_buffered, on_router=on_router)

    assert after.openapi() == before.openapi()
    joined, buffered = await _answers(before), await _answers(after)
    assert [item.status_code for item in buffered] == [200, 200, 413, 413]
    for expected, actual in zip(joined, buffered, strict=True):
        assert actual.status_code == expected.status_code
        assert actual.headers == expected.headers
        assert actual.json() == expected.json()
