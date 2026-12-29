from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Literal

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Router, public


class Sort(StrEnum):
    ASCENDING = "name"
    DESCENDING = "-name"


class Search(BaseModel):
    order: Literal["-created_at", "created_at"] = "created_at"
    reverse: Literal["created_at", "-created_at"] = "-created_at"
    operator: Literal["<", ">", "1"] = "<"
    unit: Literal["mb", "MB"] = "mb"
    style: Literal["a-b", "a_b", "a_b_1"] = "a-b"
    prefix: Literal["", "value"] = ""
    special: Literal[
        "class", "-class", "mro", "_name_", "1º", "ss", "ß", "A", "\uff21"
    ] = "mro"


router = Router(requires=public, prefix="/searches")


@router.post("", operation_id="searches.run")
async def run(search: Search, sort: Sort = Sort.ASCENDING) -> dict[Sort, Search]:
    return {sort: search}


@router.post(
    "/events", operation_id="searches.events", response_class=EventSourceResponse
)
async def events(search: Search, sort: Sort) -> AsyncIterator[Search]:
    yield search


app = Composition(features=[Feature(name="searches", routers=[router])]).build(
    FastAPI()
)
