from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Body, FastAPI, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, Field

from fastapi_canon import Composition, Error, Feature, Router, gate, public


class Note(BaseModel):
    kind: Literal["note"] = "note"
    text: str


class Link(BaseModel):
    kind: Literal["link"] = "link"
    href: str


class Entry(BaseModel):
    item: Annotated[Note | Link, Field(discriminator="kind")]


class Record(BaseModel):
    id: UUID
    label: str
    related_ids: list[Annotated[UUID, Field(json_schema_extra={"minLength": 36})]] = (
        Field(alias="relatedIds")
    )
    parent_id: UUID | None = None
    started_at: datetime
    finished_at: datetime | None = None


class RecordMissing(Exception):
    pass


class AccessDenied(Exception):
    pass


not_found = Error(error=RecordMissing, status=404, code="record_missing")
access_denied = Error(error=AccessDenied, status=403, code="access_denied")


@gate(raises=[not_found, access_denied])
async def accessible_record(record_id: UUID) -> bool:
    if record_id.int == 0:
        raise RecordMissing
    if record_id.int == 2:
        raise AccessDenied
    return True


records = Router(
    prefix="/records/{record_id}", tags=["records"], requires=accessible_record
)


@records.put(
    "",
    operation_id="records.save",
    response_model_exclude_unset=True,
)
async def save_record(
    record_id: UUID,
    record: Record,
    owner: UUID,
    x_trace: Annotated[UUID, Header()],
    since: datetime,
) -> Record:
    return record


@records.get(
    "/events",
    operation_id="records.events",
    response_class=EventSourceResponse,
)
async def record_events(
    record_id: UUID, since: datetime, owners: Annotated[list[UUID], Query()]
) -> AsyncIterator[Record]:
    yield Record(id=record_id, label="event", relatedIds=owners, started_at=since)


router = Router(requires=public)
router.include_router(records)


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
