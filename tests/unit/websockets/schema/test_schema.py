import json

from fastapi_canon import Router
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.openrpc import render_openrpc
from fastapi_canon.websockets.protocol import ServiceProtocol
from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import group_of
from tests.unit.websockets.conftest import (
    GreetingMethod,
)


def test_contract_exports_cancellation_and_only_explicit_method_deadlines():
    router = Router(namespace="deadlines")

    @router.ws.method()
    async def inherited() -> None: ...

    @router.ws.method(timeout_seconds=None)
    async def unbounded() -> None: ...

    @router.ws.method(timeout_seconds=5)
    async def bounded() -> None: ...

    app = ServiceDefinition()
    app.socket("/ws", groups=[group_of(router)])
    document = contract_of(
        app, title="Deadlines", base_url="ws://localhost"
    ).to_openrpc()
    methods = {method["name"]: method for method in document["methods"]}
    assert "x-canon-request-timeout" not in methods["deadlines.inherited"]
    assert methods["deadlines.unbounded"]["x-canon-request-timeout"] is None
    assert methods["deadlines.bounded"]["x-canon-request-timeout"] == 5
    control = document["x-canon-request-cancellation"]
    assert control["method"] == "$/cancelRequest"
    assert control["notification"] is True
    assert control["params"]["properties"]["id"]["type"] == ["integer", "string"]
    assert control["error"] == {"code": -32800, "x-canon-code": "request_cancelled"}


def test_openrpc_request_components_pin_the_method_name(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(protocol, title="Greeting Protocol")
    request = document["components"]["schemas"]["SayRequest"]

    assert request["properties"]["method"]["const"] == GreetingMethod.SAY
    assert request["properties"]["params"] == {"$ref": "#/components/schemas/SayParams"}
    assert request["required"] == ["jsonrpc", "method", "params"]


def test_params_are_optional_when_the_model_has_no_required_fields(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(protocol, title="Greeting Protocol")
    schemas = document["components"]["schemas"]

    assert schemas["SayParams"]["required"] == ["name"]
    assert "params" in schemas["SayRequest"]["required"]


def test_openrpc_describes_the_typed_change_stream(protocol: ServiceProtocol) -> None:
    document = render_openrpc(protocol, title="Greeting Protocol")

    assert document["x-canon-protocol-version"] == protocol.version
    assert "x-canon-notifications" not in document
    assert "x-canon-notification-types" not in document
    (stream,) = document["x-canon-streams"]
    assert stream["name"] == "greeting.changed"
    assert stream["open"] == "greeting.changed.open"
    assert stream["cancel"] == "greeting.changed.cancel"
    assert stream["payload"] == {"$ref": "#/components/schemas/GreetingUpdate"}
    assert document["components"]["schemas"]["GreetingUpdate"] == {
        "anyOf": [
            {"$ref": "#/components/schemas/GreetingSaid"},
            {"$ref": "#/components/schemas/GreetingForgotten"},
        ]
    }


def test_openrpc_describes_methods_by_name(protocol: ServiceProtocol) -> None:
    document = render_openrpc(protocol, title="Greeting")
    say = next(
        method for method in document["methods"] if method["name"] == GreetingMethod.SAY
    )

    assert say["summary"] == "Greet someone by name."
    assert say["paramStructure"] == "by-name"
    assert say["params"] == [
        {
            "name": "name",
            "required": True,
            "schema": {"title": "Name", "type": "string"},
        }
    ]
    assert say["result"]["schema"] == {"$ref": "#/components/schemas/SayResult"}


def test_openrpc_documents_the_declared_errors(protocol: ServiceProtocol) -> None:
    document = render_openrpc(protocol, title="Greeting")
    say = next(
        method for method in document["methods"] if method["name"] == GreetingMethod.SAY
    )
    forget = next(
        method
        for method in document["methods"]
        if method["name"] == GreetingMethod.FORGET
    )

    assert "errors" not in say
    assert forget["errors"] == [
        {
            "code": -32000,
            "message": "Unknown greeting",
            "x-canon-code": "unknown_greeting",
            "x-canon-problem-schema": {
                "$ref": "#/components/schemas/UnknownGreetingProblem"
            },
            "x-canon-problem-type": "urn:fastapi-canon:problem/unknown_greeting",
        }
    ]


def test_openrpc_does_not_add_tags(protocol: ServiceProtocol) -> None:
    document = render_openrpc(protocol, title="Greeting")
    say = next(
        method for method in document["methods"] if method["name"] == GreetingMethod.SAY
    )

    assert "tags" not in say


def test_openrpc_takes_a_missing_summary_from_the_docstring(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(protocol, title="Greeting")
    forget = next(
        method
        for method in document["methods"]
        if method["name"] == GreetingMethod.FORGET
    )

    assert forget["summary"] == "Forget a greeted name."


def test_openrpc_rewrites_every_reference_into_components(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(
        protocol,
        title="Greeting",
        connections=({"name": "local", "url": "ws://127.0.0.1:8000/ws"},),
    )

    assert "#/$defs/" not in json.dumps(document)
    assert document["servers"] == [{"name": "local", "url": "ws://127.0.0.1:8000/ws"}]
    assert "SayParams" in document["components"]["schemas"]


def test_a_request_without_params_accepts_an_omitted_or_empty_member(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(protocol, title="Greeting Protocol")
    request = document["components"]["schemas"]["ClearRequest"]

    assert request["required"] == ["jsonrpc", "method"]
    assert request["properties"]["params"] == {
        "additionalProperties": False,
        "type": "object",
    }


def test_openrpc_describes_a_method_without_params_as_taking_none(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(protocol, title="Greeting")
    greeted = _method(document, GreetingMethod.GREETED)

    assert greeted["params"] == []
    assert "x-canon-params-schema" not in greeted
    assert greeted["result"]["schema"] == {"$ref": "#/components/schemas/GreetedResult"}


def test_openrpc_still_names_the_request_schema_of_a_method_without_params(
    protocol: ServiceProtocol,
) -> None:
    document = render_openrpc(protocol, title="Greeting")

    assert _method(document, GreetingMethod.CLEAR)["x-canon-request-schema"] == {
        "$ref": "#/components/schemas/ClearRequest"
    }


def _method(document: dict[str, object], name: str) -> dict[str, object]:
    methods: list[dict[str, object]] = document["methods"]
    return next(method for method in methods if method["name"] == name)
