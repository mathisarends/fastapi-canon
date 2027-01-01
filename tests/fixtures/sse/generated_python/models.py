from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


class FixtureEventType(StrEnum):
    DONE = "done"
    NESTED = "nested"


class MetadataMode(StrEnum):
    FAST = "fast"
    FULL = "full"


class InternalServerProblem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    code: Literal["internal_error"]
    detail: str | None = None
    instance: str | None = None
    status: Literal[500]
    title: str
    type: Literal["urn:fastapi-canon:problem/internal_error"]
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)  # pyright: ignore[reportIncompatibleVariableOverride] -- Pydantic supports typed extras

    @field_validator("detail", "instance", mode="before")
    @classmethod
    def _reject_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field may be omitted but cannot be null")
        return value


type MetadataLimits = dict[str, int]


type NestedEventsError = RequestValidationProblem | InternalServerProblem


type NestedEventsErrorBody = NestedEventsError


type NestedEventsLabels = list[str] | None


type NestedEventsXTrace = str | None


class RequestValidationProblem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    code: Literal["validation_error"]
    detail: str | None = None
    instance: str | None = None
    issues: list[RequestValidationProblemIssuesItem]
    status: Literal[422]
    title: str
    type: Literal["urn:fastapi-canon:problem/validation_error"]
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)  # pyright: ignore[reportIncompatibleVariableOverride] -- Pydantic supports typed extras

    @field_validator("detail", "instance", mode="before")
    @classmethod
    def _reject_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field may be omitted but cannot be null")
        return value


class RequestValidationProblemIssuesItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    code: str
    exclusive: bool | None = None
    limit: (int | float) | None = None
    message: str
    path: list[(str | int)]

    @field_validator("exclusive", "limit", mode="before")
    @classmethod
    def _reject_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field may be omitted but cannot be null")
        return value


InternalServerProblem.model_rebuild()
RequestValidationProblem.model_rebuild()
RequestValidationProblemIssuesItem.model_rebuild()
