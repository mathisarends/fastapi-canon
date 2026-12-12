from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import Body, FastAPI, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from fastapi_canon import APIRouter, Composition, Feature


class Note(BaseModel):
    kind: Literal["note"] = "note"
    text: str


class Link(BaseModel):
    kind: Literal["link"] = "link"
    href: str


class Entry(BaseModel):
    item: Annotated[Note | Link, Field(discriminator="kind")]


router = APIRouter()


@router.post("/items/{key}", operation_id="items.notes.save", tags=["public"])
async def save(
    key: str,
    entry: Entry,
    x_trace: Annotated[str, Header()],
    request: Request,
    tags: Annotated[list[str], Query()],
    page: Annotated[int, Query(ge=1)] = 1,
) -> Entry:
    if isinstance(entry.item, Note):
        entry.item.text = "|".join(
            (key, entry.item.text, x_trace, request.headers["authorization"], *tags)
        )
    return entry


@router.put("/data", operation_id="sendData", tags=["files", "public"], status_code=204)
async def upload(
    payload: Annotated[bytes, Body(media_type="application/octet-stream")],
) -> Response:
    return Response(status_code=204 if payload == b"\x00\xff" else 400)


@router.get(
    "/data",
    operation_id="files.download",
    tags=["public"],
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def download() -> StreamingResponse:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"abc"
        yield b"def"

    return StreamingResponse(chunks(), media_type="application/octet-stream")


@router.get("/internal", operation_id="internal.private", tags=["private"])
async def internal() -> bool:
    return True


app = Composition(features=[Feature(name="transfer", routers=[router])]).build(
    FastAPI()
)
