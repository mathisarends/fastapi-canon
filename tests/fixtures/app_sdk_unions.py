from typing import Any, Literal

from fastapi import FastAPI
from pydantic import BaseModel, create_model

from fastapi_canon import Composition, Feature, Router, public


class Failed(BaseModel):
    status: Literal["failed"]
    error_message: str


class Expired(BaseModel):
    status: Literal["expired"]
    expired_at: str


class Job(BaseModel):
    status: str
    job_id: int
    error_message: str | None = None


type Ended = Failed | Expired


class Item(BaseModel):
    item_id: int
    item_state: Literal["open", "closed"]
    item_color: Literal["red", "blue"]


class Created(BaseModel):
    object: Literal["event"]
    type: Literal["created"]
    changed_item: Item


class Deleted(BaseModel):
    object: Literal["event"]
    type: Literal["deleted"]
    changed_item: dict[str, Any]


class Synced(BaseModel):
    object: Literal["event"]
    type: str
    changed_item: Item


KINDS = ("add", "sub", "mul", "div", "min", "max", "pow", "mod")
type Expression = Add | Sub | Mul | Div | Min | Max | Pow | Mod
Add, Sub, Mul, Div, Min, Max, Pow, Mod = (
    create_model(
        kind.title(),
        __module__=__name__,
        node_kind=(Literal[kind], ...),
        child_nodes=(list["Expression"], ...),
    )
    for kind in KINDS
)


class Unions(BaseModel):
    outcomes: list[Ended | Job | None] = []
    changes: list[Created | Deleted | Synced] = []
    expression: Expression | None = None


unions = Router(requires=public, namespace="unions")


@unions.post("/unions")
async def echo(body: Unions) -> Unions:
    return body


app = Composition(features=[Feature(name="unions", routers=[unions])]).build(FastAPI())
