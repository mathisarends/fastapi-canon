from collections.abc import AsyncIterator
from typing import Annotated, Literal, TypeAliasType

import pytest
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.namespace import WebSocketNamespace
from fastapi_canon.websockets.openrpc import render_openrpc
from pydantic import AliasPath, BaseModel, Field, create_model


class Snapshot(BaseModel):
    type: Literal["snapshot"] = "snapshot"


class LampChanged(BaseModel):
    type: Literal["lamp.changed"] = "lamp.changed"


type HomeEvent = Annotated[Snapshot | LampChanged, Field(discriminator="type")]
type Latest = Snapshot


def test_named_unions_keep_their_name_in_the_contract() -> None:
    home = WebSocketNamespace("home")

    @home.stream()
    async def watch() -> AsyncIterator[HomeEvent]:
        yield Snapshot()

    @home.method()
    async def current() -> HomeEvent:
        return Snapshot()

    @home.method()
    async def replay(event: HomeEvent) -> None: ...

    document = render_openrpc(home.protocol, title="Home")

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
    home = WebSocketNamespace("home")

    @home.stream()
    async def latest() -> AsyncIterator[Latest]:
        yield Snapshot()

    document = render_openrpc(home.protocol, title="Home")

    assert document["x-canon-streams"][0]["payload"] == {
        "$ref": "#/components/schemas/Snapshot"
    }
    assert "Latest" not in document["components"]["schemas"]


def test_rendering_rejects_two_distinct_unions_sharing_a_name() -> None:
    home = WebSocketNamespace("home")

    @home.stream()
    async def watch() -> AsyncIterator[HomeEvent]:
        yield Snapshot()

    @home.stream()
    async def lamps() -> AsyncIterator[TypeAliasType("HomeEvent", LampChanged | None)]:
        yield None

    with pytest.raises(ProtocolDefinitionError, match="Duplicate protocol schema name"):
        render_openrpc(home.protocol, title="Home")


def test_rendering_rejects_two_distinct_types_sharing_a_schema_name() -> None:
    ParamsA = create_model("Dup", value=(int, ...))
    ParamsB = create_model("Dup", value=(str, ...))

    router = WebSocketNamespace("greeting")

    @router.method("a")
    async def a(params: ParamsA) -> None: ...

    @router.method("b")
    async def b(params: ParamsB) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate protocol schema name"):
        render_openrpc(router.protocol, title="Greeting")


@pytest.mark.parametrize("alias", ["first", AliasPath("nested", "value")])
def test_unrepresentable_request_alias_has_a_contract_error(
    alias: str | AliasPath,
) -> None:
    class Params(BaseModel):
        first: int
        second: str = Field(validation_alias=alias)

    channel = WebSocketNamespace()

    @channel.method()
    async def read(params: Params) -> int:
        return params.first

    with pytest.raises(
        ProtocolDefinitionError, match=r"maps both|flat validation alias"
    ):
        render_openrpc(channel.protocol, title="Params")
