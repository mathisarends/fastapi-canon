from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import FixtureEventType, MetadataLimits, MetadataMode


class DoneEvent(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    count: int
    type: Literal[FixtureEventType.DONE]


type FixtureEvent = Annotated[NestedEvent | DoneEvent, Field(discriminator="type")]


class Metadata(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    labels: list[str]
    limits: MetadataLimits
    mode: MetadataMode = MetadataMode.FAST
    note: str | None = None


class NestedEvent(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    children: list[NestedEvent] | None = None
    external_id: str = Field(default=..., alias="external-id")
    metadata: Metadata
    type: Literal[FixtureEventType.NESTED]

    @field_validator("children", mode="before")
    @classmethod
    def _reject_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field may be omitted but cannot be null")
        return value


DoneEvent.model_rebuild()
Metadata.model_rebuild()
NestedEvent.model_rebuild()
