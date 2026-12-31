from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class _WireModel(BaseModel):
    model_config = ConfigDict(validate_by_name=True)


class BrowserTabsOpenParams(_WireModel):
    model_config = ConfigDict(extra="forbid")
    url: str


class Tab(_WireModel):
    id: str
    url: str


_WireModel.model_rebuild()
BrowserTabsOpenParams.model_rebuild()
Tab.model_rebuild()
