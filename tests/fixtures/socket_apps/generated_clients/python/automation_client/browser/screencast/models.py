from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class _WireModel(BaseModel):
    model_config = ConfigDict(validate_by_name=True)


class BrowserScreencastStartParams(_WireModel):
    model_config = ConfigDict(extra="forbid")
    quality: int = 80


_WireModel.model_rebuild()
BrowserScreencastStartParams.model_rebuild()
