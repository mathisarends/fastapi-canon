from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, JsonValue, field_validator


class FixtureEventType(StrEnum):
    DONE = "done"
    NESTED = "nested"


class MetadataMode(StrEnum):
    FAST = "fast"
    FULL = "full"


class HttpValidationError(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    detail: list[ValidationError] | None = None

    @field_validator("detail", mode="before")
    @classmethod
    def _reject_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field may be omitted but cannot be null")
        return value


type MetadataLimits = dict[str, int]


type NestedEventsError = HttpValidationError


type NestedEventsErrorBody = NestedEventsError


type NestedEventsLabels = list[str] | None


type NestedEventsXTrace = str | None


class ValidationError(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    ctx: ValidationErrorCtx | None = None
    input: JsonValue = None
    loc: list[(str | int)]
    msg: str
    type: str

    @field_validator("ctx", mode="before")
    @classmethod
    def _reject_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field may be omitted but cannot be null")
        return value


type ValidationErrorCtx = dict[str, JsonValue]


HttpValidationError.model_rebuild()
ValidationError.model_rebuild()
