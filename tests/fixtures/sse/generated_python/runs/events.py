from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import RunUpdateType


class RunFailed(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    reason: str
    type: Literal[RunUpdateType.RUN_FAILED]


type RunUpdate = Annotated[TokenDelta | RunFailed, Field(discriminator="type")]


class TokenDelta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    token_text: str = Field(default=..., alias="token-text")
    type: Literal[RunUpdateType.TOKEN_DELTA]


RunFailed.model_rebuild()
TokenDelta.model_rebuild()
