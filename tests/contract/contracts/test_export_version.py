from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from openapi_spec_validator import OpenAPIV31SpecValidator
from pydantic import BaseModel

from fastapi_canon import Composition, Feature, Router, export_contracts, public
from fastapi_canon.codegen.openapi import validate_contract
from fastapi_canon.contracts import ContractSelection


class Item(BaseModel):
    name: str


def exported(app: FastAPI, *, stream: str = "") -> dict[str, Any]:
    router = Router(requires=public)

    @router.post("/items")
    async def create(item: Item) -> Item:
        return item

    if stream == "sse":

        @router.get("/events", response_class=EventSourceResponse)
        async def events() -> AsyncIterator[Item]:
            yield Item(name="first")

    if stream == "jsonl":

        @router.get("/lines")
        async def lines() -> AsyncIterator[Item]:
            yield Item(name="first")

    feature = Feature(name="items", routers=[router])
    document = export_contracts(Composition(features=[feature]).build(app)).openapi
    assert document is not None
    return document


def test_app_without_streams_exports_openapi_3_1() -> None:
    document = exported(FastAPI())

    assert document["openapi"] == "3.1.0"
    OpenAPIV31SpecValidator(document).validate()
    validate_contract(document)


@pytest.mark.parametrize("stream", ["sse", "jsonl"])
def test_stream_item_schema_exports_openapi_3_2(stream: str) -> None:
    document = exported(FastAPI(), stream=stream)

    assert document["openapi"] == "3.2.0"
    validate_contract(document)


@pytest.mark.parametrize(
    ("path", "version"), [("/items", "3.1.0"), ("/events", "3.2.0")]
)
def test_selected_routes_decide_the_version(path: str, version: str) -> None:
    router = Router(requires=public)

    @router.get("/items")
    async def items() -> list[Item]:
        return []

    @router.get("/events", response_class=EventSourceResponse)
    async def events() -> AsyncIterator[Item]:
        yield Item(name="first")

    feature = Feature(name="items", routers=[router])
    app = Composition(features=[feature]).build(FastAPI())

    selected = export_contracts(app, selection=ContractSelection(paths=(path,)))

    assert selected.openapi is not None
    assert selected.openapi["openapi"] == version
    validate_contract(selected.openapi)


def test_handwritten_openapi_3_2_field_exports_openapi_3_2() -> None:
    document = exported(FastAPI(openapi_tags=[{"name": "items", "summary": "Items"}]))

    assert document["openapi"] == "3.2.0"
    validate_contract(document)


def test_declared_openapi_3_2_is_kept() -> None:
    app = FastAPI()
    app.openapi_version = "3.2.0"

    assert exported(app)["openapi"] == "3.2.0"
