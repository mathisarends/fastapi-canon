from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Header, Query
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, Field

from fastapi_canon import Composition, Event, Router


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


class TokenDelta(BaseModel):
    type: Literal["token.delta"]
    token_text: str = Field(alias="token-text")


class RunFailed(BaseModel):
    type: Literal["run.failed"]
    reason: str


type RunUpdate = Annotated[TokenDelta | RunFailed, Field(discriminator="type")]

updates = Router()


@updates.get("/updates", response_class=EventSourceResponse, operation_id="runs.events")
async def events(*, fail: bool = False) -> AsyncIterator[Event[RunUpdate]]:
    token = TokenDelta.model_validate({"type": "token.delta", "token-text": "one"})
    yield Event(data=token, event=token.type, id="shard:7 /opaque==")
    if fail:
        raise RuntimeError("private storage failure")
    yield Event(data=token, event=token.type, id="")
    yield Event(
        data=RunFailed(type="run.failed", reason="no quota"), event="run.failed"
    )


@updates.get("/end", response_class=EventSourceResponse, operation_id="runs.end")
async def end() -> AsyncIterator[Event[DoneEvent]]:
    yield Event(data=DoneEvent(type="done", count=2))


app = FastAPI()
app.include_router(router)
app.include_router(updates)
Composition().build(app)
