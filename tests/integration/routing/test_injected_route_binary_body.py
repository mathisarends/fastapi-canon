import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Annotated

import pytest
from dishka import Provider, Scope
from fastapi import APIRouter, Body, Depends, FastAPI, File, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.sse import EventSourceResponse
from httpx import ASGITransport, AsyncClient

from fastapi_canon import (
    BinaryBody,
    CanonResponse,
    Composition,
    Feature,
    Inject,
    Router,
    public,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.openapi import export_openapi

BinaryChunks = Annotated[AsyncIterator[bytes], BinaryBody("application/octet-stream")]
type ChunksAlias = Annotated[AsyncIterator[bytes], BinaryBody("image/jpeg")]
type BytesAlias = Annotated[bytes, BinaryBody("image/jpeg")]
type Data = bytes


async def test_binary_body_streams_until_the_client_finishes_sending() -> None:
    router = Router(requires=public)
    first_received = asyncio.Event()

    @router.put("/files/{file_id}")
    async def upload(
        file_id: str, chunks: BinaryChunks, prefix: Inject[str]
    ) -> dict[str, str]:
        data = bytearray()
        async for chunk in chunks:
            data.extend(chunk)
            if data == b"\x00first":
                first_received.set()
        return {"id": prefix + file_id, "hex": data.hex()}

    async def send_chunks() -> AsyncIterator[bytes]:
        yield b"\x00first"
        await asyncio.wait_for(first_received.wait(), timeout=5)
        yield b"last\xff"

    provider = Provider()
    provider.provide(lambda: "stored-", provides=str, scope=Scope.APP)
    app = Composition(
        features=[Feature(name="uploads", routers=[router], providers=[provider])]
    ).build(FastAPI())

    operation = export_openapi(app)["paths"]["/files/{file_id}"]["put"]
    assert operation["requestBody"] == {
        "required": True,
        "content": {
            "application/octet-stream": {
                "schema": {"type": "string", "format": "binary"}
            }
        },
    }
    async with (
        asyncio.timeout(10),
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.put(
            "/files/report",
            content=send_chunks(),
            headers={"Content-Type": "application/octet-stream"},
        )
    assert response.status_code == 200
    assert response.json() == {"id": "stored-report", "hex": "0066697273746c617374ff"}


async def _joined(chunks: ChunksAlias) -> str:
    return b"".join([chunk async for chunk in chunks]).hex()


async def _whole(data: Annotated[bytes, BinaryBody("image/jpeg")]) -> str:
    return data.hex()


def _whole_sync(data: BytesAlias) -> str:
    return data.hex()


async def _nested(data: Annotated[Data, BinaryBody("image/jpeg")]) -> str:
    return data.hex()


@pytest.mark.parametrize("endpoint", [_joined, _whole, _whole_sync, _nested])
async def test_binary_body_delivers_bytes_and_aliased_forms(
    endpoint: Callable[..., object],
) -> None:
    router = Router(requires=public, max_body_size=4)
    router.put("/avatar")(endpoint)
    app = Composition(features=[Feature(name="uploads", routers=[router])]).build(
        FastAPI()
    )

    operation = export_openapi(app)["paths"]["/avatar"]["put"]
    assert set(operation["requestBody"]["content"]) == {"image/jpeg"}
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        accepted = await client.put("/avatar", content=b"\x00\xff")
        rejected = await client.put("/avatar", content=b"12345")
    assert accepted.json() == "00ff"
    assert rejected.status_code == 413


async def test_event_stream_receives_the_whole_binary_body() -> None:
    router = Router(requires=public)

    @router.post("/scans", max_body_size=8, response_class=EventSourceResponse)
    async def scan(data: BytesAlias) -> AsyncIterator[int]:
        yield len(data)

    app = Composition(features=[Feature(name="scans", routers=[router])]).build(
        FastAPI()
    )
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post("/scans", content=b"123")
    assert response.text.startswith("data: 3\n")


def test_bytes_body_without_a_limit_names_the_fix() -> None:
    router = Router(requires=public)

    with pytest.raises(ConfigurationError, match="Set max_body_size= on the route"):
        router.put("/avatar")(_whole)


def test_routes_returning_none_export_null() -> None:
    router = Router(requires=public)
    native = APIRouter()

    async def nothing() -> None: ...

    async def binary(chunks: BinaryChunks) -> None: ...

    class Endpoint:
        async def __call__(self) -> None: ...

    router.put("/plain", name="plain")(nothing)
    router.put("/binary")(binary)
    router.put("/callable", name="callable")(Endpoint())
    router.put("/accepted", name="accepted", response=CanonResponse.json(status=202))(
        nothing
    )
    router.put(
        "/declared", name="declared", response=CanonResponse.json({"type": "object"})
    )(nothing)
    router.put("/html", name="html", response_class=HTMLResponse)(nothing)
    router.put("/opt-out", name="opt_out", response_model=None)(nothing)
    router.put("/empty", name="empty", status_code=204)(nothing)
    native.put("/native")(nothing)
    router.include_router(native)

    app = FastAPI()
    app.include_router(router)
    schemas = {}
    for path, item in app.openapi()["paths"].items():
        (success,) = (
            response
            for status, response in item["put"]["responses"].items()
            if status.startswith("2")
        )
        contents = success.get("content", {}).values()
        schemas[path] = [media["schema"].get("type") for media in contents]
    assert schemas == {
        "/plain": ["null"],
        "/binary": ["null"],
        "/callable": ["null"],
        "/accepted": ["null"],
        "/declared": ["object"],
        "/html": ["string"],
        "/opt-out": [None],
        "/empty": [],
        "/native": [None],
    }


def test_binary_body_rejects_two_stream_consumers() -> None:
    router = Router(requires=public)

    async def upload(first: BinaryChunks, second: BinaryChunks) -> None:
        pass

    with pytest.raises(ConfigurationError, match="only one BinaryBody"):
        router.put("/files")(upload)


@pytest.mark.parametrize(
    "body_type",
    [Annotated[bytes, Body()], Annotated[UploadFile, File()]],
    ids=["buffered", "multipart"],
)
def test_binary_body_rejects_a_second_body_parameter(body_type: object) -> None:
    router = Router(requires=public)

    async def upload(chunks: BinaryChunks, parsed: body_type) -> None:  # type: ignore[valid-type]  # Parametrized annotation is a runtime value.
        pass

    with pytest.raises(ConfigurationError, match="cannot be combined with"):
        router.put("/files")(upload)


def test_binary_body_rejects_a_body_dependency_inherited_on_inclusion() -> None:
    router = Router(requires=public)

    @router.put("/files")
    async def upload(chunks: BinaryChunks) -> None:
        pass

    def consumes_body(parsed: Annotated[bytes, Body()]) -> None:
        pass

    app = FastAPI(dependencies=[Depends(consumes_body)])
    app.include_router(router)
    with pytest.raises(ConfigurationError, match="cannot be combined with"):
        app.openapi()


def test_binary_body_rejects_a_handwritten_request_body() -> None:
    router = Router(requires=public)

    async def upload(chunks: BinaryChunks) -> None:
        pass

    with pytest.raises(ConfigurationError, match="conflicts with openapi_extra"):
        router.put("/files", openapi_extra={"requestBody": {}})(upload)
