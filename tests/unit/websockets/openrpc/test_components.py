from collections.abc import AsyncIterator
from typing import Annotated, Literal, TypeAliasType

import pytest
from pydantic import AliasPath, BaseModel, Field, create_model

from fastapi_canon import Router
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.openrpc import render_openrpc
from tests.fixtures.websocket_calls import group_of


class Snapshot(BaseModel):
    type: Literal["snapshot"] = "snapshot"


class LampChanged(BaseModel):
    type: Literal["lamp.changed"] = "lamp.changed"


type HomeEvent = Annotated[Snapshot | LampChanged, Field(discriminator="type")]
type Latest = Snapshot


def test_named_unions_keep_their_name_in_the_contract() -> None:
    home = Router(namespace="home")

    @home.ws.stream()
    async def watch() -> AsyncIterator[HomeEvent]:
        yield Snapshot()

    @home.ws.method()
    async def current() -> HomeEvent:
        return Snapshot()

    @home.ws.method()
    async def replay(event: HomeEvent) -> None: ...

    document = render_openrpc(group_of(home).protocol, title="Home")

    named = {"$ref": "#/components/schemas/HomeEvent"}
    methods = {method["name"]: method for method in document["methods"]}
    assert document["x-canon-streams"][0]["payload"] == named
    assert methods["home.current"]["result"]["schema"] == named
    assert methods["home.replay"]["params"][0]["schema"] == named
    assert document["components"]["schemas"]["HomeEvent"]["oneOf"] == [
        {"$ref": "#/components/schemas/Snapshot"},
        {"$ref": "#/components/schemas/LampChanged"},
    ]


def test_an_alias_of_one_model_refers_to_the_model() -> None:
    home = Router(namespace="home")

    @home.ws.stream()
    async def latest() -> AsyncIterator[Latest]:
        yield Snapshot()

    document = render_openrpc(group_of(home).protocol, title="Home")

    assert document["x-canon-streams"][0]["payload"] == {
        "$ref": "#/components/schemas/Snapshot"
    }
    assert "Latest" not in document["components"]["schemas"]


def test_rendering_rejects_two_distinct_unions_sharing_a_name() -> None:
    home = Router(namespace="home")

    @home.ws.stream()
    async def watch() -> AsyncIterator[HomeEvent]:
        yield Snapshot()

    @home.ws.stream()
    async def lamps() -> AsyncIterator[TypeAliasType("HomeEvent", LampChanged | None)]:
        yield None

    with pytest.raises(ProtocolDefinitionError, match="Duplicate protocol schema name"):
        render_openrpc(group_of(home).protocol, title="Home")


def test_rendering_rejects_two_distinct_types_sharing_a_schema_name() -> None:
    ParamsA = create_model("Dup", value=(int, ...))
    ParamsB = create_model("Dup", value=(str, ...))

    router = Router(namespace="greeting")

    @router.ws.method(name="a")
    async def a(params: ParamsA) -> None: ...

    @router.ws.method(name="b")
    async def b(params: ParamsB) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate protocol schema name"):
        render_openrpc(group_of(router).protocol, title="Greeting")


@pytest.mark.parametrize("alias", ["first", AliasPath("nested", "value")])
def test_unrepresentable_request_alias_has_a_contract_error(
    alias: str | AliasPath,
) -> None:
    class Params(BaseModel):
        first: int
        second: str = Field(validation_alias=alias)

    channel = Router()

    @channel.ws.method()
    async def read(params: Params) -> int:
        return params.first

    with pytest.raises(
        ProtocolDefinitionError, match=r"maps both|flat validation alias"
    ):
        render_openrpc(group_of(channel).protocol, title="Params")
