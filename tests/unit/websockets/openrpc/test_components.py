import pytest
from fastapi_canon import WebSocketNamespace
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.openrpc import render_openrpc
from pydantic import AliasPath, BaseModel, Field, create_model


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
