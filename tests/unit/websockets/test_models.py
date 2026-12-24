import pytest
from fastapi_canon import Inject
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.namespace import WebSocketNamespace
from fastapi_canon.websockets.openrpc import render_openrpc
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tests.fixtures.websocket_calls import server_for
from tests.fixtures.websockets import CamelModel


class NavigateParams(CamelModel):
    project_id: str
    ignore_cache: bool


class NavigateResult(CamelModel):
    active_project_id: str


navigation_channel = WebSocketNamespace("browser.nav")


class Navigation:
    def __init__(self) -> None:
        self.params: NavigateParams | None = None


@navigation_channel.method("navigate")
async def navigate(
    params: NavigateParams,
    navigation: Inject[Navigation],
) -> NavigateResult:
    navigation.params = params
    return NavigateResult(active_project_id=params.project_id)


navigation_app = navigation_channel


def test_websocket_models_use_snake_case_in_python_and_camel_case_on_the_wire() -> None:
    by_name = NavigateParams(project_id="p1", ignore_cache=True)
    by_alias = NavigateParams.model_validate({"projectId": "p2", "ignoreCache": False})

    assert by_name.project_id == "p1"
    assert by_alias.project_id == "p2"
    assert by_name.model_dump() == {"projectId": "p1", "ignoreCache": True}
    with pytest.raises(ValidationError):
        NavigateParams(project_id="p1", ignore_cache=True, unexpected=True)


def test_openrpc_uses_the_canonical_wire_field_names() -> None:
    document = render_openrpc(navigation_app.protocol, title="Navigation")
    method = document["methods"][0]

    assert method["params"] == [
        {
            "name": "projectId",
            "required": True,
            "schema": {"title": "Projectid", "type": "string"},
        },
        {
            "name": "ignoreCache",
            "required": True,
            "schema": {"title": "Ignorecache", "type": "boolean"},
        },
    ]
    assert set(document["components"]["schemas"]["NavigateResult"]["properties"]) == {
        "activeProjectId"
    }


async def test_server_accepts_camel_case_and_serializes_results_with_aliases() -> None:
    handler = Navigation()

    class Resolver:
        async def resolve(self, dependency: type[Navigation]) -> Navigation:
            return handler

    response = await server_for(navigation_app, resolver=Resolver()).handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "browser.nav.navigate",
            "params": {"projectId": "p1", "ignoreCache": True},
        }
    )

    assert handler.params == NavigateParams(project_id="p1", ignore_cache=True)
    assert response is not None
    assert response.model_dump(mode="json")["result"] == {"activeProjectId": "p1"}


def test_contract_rejects_colliding_wire_field_names() -> None:
    class CollidingParams(CamelModel):
        foo_bar: str
        fooBar: str

    router = WebSocketNamespace("collision")

    @router.method("test")
    async def test(params: CollidingParams) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="wire field 'fooBar'"):
        render_openrpc(router.protocol, title="Collision")


PLAIN_PAYLOAD = {
    "project_name": "canon",
    "display_name": "Canon",
    "child": {"child_name": "nested"},
}


@pytest.mark.parametrize(
    ("extra", "additional_properties", "extended_result", "extended_error"),
    [
        pytest.param(
            "allow", True, [PLAIN_PAYLOAD | {"future": True}], None, id="allow"
        ),
        pytest.param("ignore", None, [PLAIN_PAYLOAD], None, id="ignore"),
        pytest.param("forbid", False, None, -32602, id="forbid"),
    ],
)
async def test_plain_pydantic_models_keep_declared_aliases_and_extra_policy(
    extra, additional_properties, extended_result, extended_error
):
    class Child(BaseModel):
        child_name: str

    class Plain(BaseModel):
        model_config = ConfigDict(
            extra=extra, validate_by_name=False, validate_by_alias=True
        )
        project_name: str
        label: str = Field(alias="display_name")
        child: Child

    channel = WebSocketNamespace()

    @channel.method()
    async def echo(params: Plain) -> list[Plain]:
        assert type(params) is Plain
        return [params]

    document = render_openrpc(channel.protocol, title="Declared models")
    assert set(document["components"]["schemas"]["Plain"]["properties"]) == {
        "project_name",
        "display_name",
        "child",
    }
    assert (
        document["components"]["schemas"]["Plain"].get("additionalProperties")
        == additional_properties
    )
    assert set(document["components"]["schemas"]["Child"]["properties"]) == {
        "child_name"
    }
    server = server_for(channel)
    payload = PLAIN_PAYLOAD
    response = await server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "echo", "params": payload}
    )
    assert response is not None
    assert response.model_dump(mode="json")["result"] == [payload]
    response = await server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "echo",
            "params": payload | {"future": True},
        }
    )
    assert response is not None
    wire = response.model_dump(mode="json")
    assert wire.get("result") == extended_result
    assert wire.get("error", {}).get("code") == extended_error
    wrong_alias = {
        key: value for key, value in payload.items() if key != "display_name"
    } | {"label": "Canon"}
    response = await server.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "echo", "params": wrong_alias}
    )
    assert response is not None
    assert response.model_dump(mode="json")["error"]["code"] == -32602
