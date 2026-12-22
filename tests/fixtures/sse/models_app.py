from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Header, Query
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, Field


class Metadata(BaseModel):
    labels: list[str]
    limits: dict[str, int]
    note: str | None = None
    mode: Literal["fast", "full"] = "fast"


class NestedEvent(BaseModel):
    type: Literal["nested"]
    external_id: Annotated[str, Field(alias="external-id")]
    metadata: Metadata
    children: list[NestedEvent] = Field(default_factory=list)


class DoneEvent(BaseModel):
    type: Literal["done"]
    count: int


type FixtureEvent = Annotated[NestedEvent | DoneEvent, Field(discriminator="type")]

router = APIRouter(tags=["fixtures"])


@router.get(
    "/nested/{item_id}",
    response_class=EventSourceResponse,
    response_description="Stream of JSON events",
    operation_id="nested_events",
)
async def nested_events(
    item_id: int,
    labels: Annotated[list[str] | None, Query()] = None,
    x_trace: Annotated[str | None, Header()] = None,
) -> AsyncIterator[FixtureEvent]:
    yield NestedEvent(
        type="nested",
        **{
            "external-id": str(item_id),
            "metadata": Metadata(labels=labels or [], limits={"max": 3}, note=x_trace),
        },
    )
    yield DoneEvent(type="done", count=1)


app = FastAPI()
app.include_router(router)
