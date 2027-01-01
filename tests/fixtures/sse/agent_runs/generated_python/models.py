from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


class RunEventType(StrEnum):
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    RUN_STARTED = "run.started"
    TOKEN_DELTA = "token.delta"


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


class RunRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    prompt: Annotated[str, Field(max_length=500, min_length=1)]


type StreamPromptError = RequestValidationProblem | InternalServerProblem


type StreamPromptErrorBody = StreamPromptError


type StreamRunEventsDelay = Annotated[float, Field(le=1, ge=0)]


type StreamRunEventsError = RequestValidationProblem | InternalServerProblem


type StreamRunEventsErrorBody = StreamRunEventsError


InternalServerProblem.model_rebuild()
RequestValidationProblem.model_rebuild()
RequestValidationProblemIssuesItem.model_rebuild()
RunRequest.model_rebuild()
