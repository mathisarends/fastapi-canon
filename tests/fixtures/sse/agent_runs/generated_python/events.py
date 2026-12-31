from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import RunEventType


class RunCompleted(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    run_id: str
    type: Literal[RunEventType.RUN_COMPLETED]


type RunEvent = Annotated[
    RunStarted | TokenDelta | RunCompleted | RunFailed, Field(discriminator="type")
]


class RunFailed(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    message: str
    type: Literal[RunEventType.RUN_FAILED]


class RunStarted(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    run_id: str
    type: Literal[RunEventType.RUN_STARTED]


class TokenDelta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    text: str
    type: Literal[RunEventType.TOKEN_DELTA]


RunCompleted.model_rebuild()
RunFailed.model_rebuild()
RunStarted.model_rebuild()
TokenDelta.model_rebuild()
