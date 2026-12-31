from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _WireModel(BaseModel):
    model_config = ConfigDict(validate_by_name=True)


class Ping(_WireModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ping"] = "ping"
    value: int

    def model_post_init(self, _: object, /) -> None:
        self.__pydantic_fields_set__.update(("type",))


class Pong(_WireModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["pong"] = "pong"
    value: int

    def model_post_init(self, _: object, /) -> None:
        self.__pydantic_fields_set__.update(("type",))


_WireModel.model_rebuild()
Ping.model_rebuild()
Pong.model_rebuild()
