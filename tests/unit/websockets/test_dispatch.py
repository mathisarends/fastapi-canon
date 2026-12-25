from decimal import Decimal

import pytest
from pydantic import BaseModel, Field

from fastapi_canon import Router
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.dispatch import Dispatcher
from fastapi_canon.websockets.errors import (
    InvalidParamsError,
    MethodNotFoundError,
)
from fastapi_canon.websockets.protocol import ServiceProtocol
from fastapi_canon.websockets.testing import WebSocketTestClient
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import Services, app_for
from tests.unit.websockets.conftest import (
    GreetingMethod,
    GreetingState,
    SayParams,
    SayResult,
)


def _dispatcher(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> Dispatcher:
    return Dispatcher(protocol, resolver=Services(handler))


def _request(name: str, params: dict[str, object]) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": 1, "method": name, "params": params}


def test_parsing_resolves_the_method_and_validates_the_params(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> None:
    dispatcher = _dispatcher(protocol, handler)

    invocation = dispatcher.parse_request(
        _request(GreetingMethod.SAY, {"name": "Mathis"})
    )

    assert invocation.method.handler_name == "say"
    assert isinstance(invocation.params, SayParams)
    assert type(invocation.params) is SayParams
    assert invocation.params.name == "Mathis"
    assert invocation.request.expects_response


async def test_execution_invokes_the_bound_handler(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> None:
    dispatcher = _dispatcher(protocol, handler)
    invocation = dispatcher.parse_request(
        _request(GreetingMethod.SAY, {"name": "Mathis"})
    )

    result = await dispatcher.execute(invocation)

    assert result == SayResult(text="Hello, Mathis!")
    assert handler.greeted == ["Mathis"]


def test_a_request_without_an_id_is_a_notification(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> None:
    dispatcher = _dispatcher(protocol, handler)

    invocation = dispatcher.parse_request(
        {"jsonrpc": "2.0", "method": GreetingMethod.SAY, "params": {"name": "M"}}
    )

    assert not invocation.request.expects_response


def test_unknown_methods_are_rejected(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> None:
    dispatcher = _dispatcher(protocol, handler)

    with pytest.raises(MethodNotFoundError):
        dispatcher.parse_request(_request("greeting.unknown", {}))


def test_invalid_params_name_the_offending_field(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> None:
    dispatcher = _dispatcher(protocol, handler)

    with pytest.raises(InvalidParamsError) as error:
        dispatcher.parse_request(_request(GreetingMethod.SAY, {}))

    assert "params.name" in error.value.message
    assert error.value.code == "validation_error"


def test_params_sent_to_a_method_without_params_are_rejected(
    protocol: ServiceProtocol,
    handler: GreetingState,
) -> None:
    dispatcher = _dispatcher(protocol, handler)

    with pytest.raises(InvalidParamsError) as error:
        dispatcher.parse_request(_request(GreetingMethod.CLEAR, {"name": "Mathis"}))

    assert "params.name" in error.value.message
    assert error.value.code == "validation_error"


def test_foreign_model_params_keep_declared_class_and_field_names() -> None:
    class ForeignParams(BaseModel):
        user_id: int

    router = Router(namespace="foreign")

    @router.ws.method()
    async def accept(params: ForeignParams) -> None: ...

    invocation = Dispatcher(group_of(router).protocol).parse_request(
        _request("foreign.accept", {"user_id": 7})
    )
    assert type(invocation.params) is ForeignParams
    assert invocation.params.user_id == 7


class PriceRow(BaseModel):
    unit_price: Decimal


class PriceView(BaseModel):
    unit_price: float = Field(serialization_alias="unitPrice")


@pytest.mark.parametrize(
    "returned",
    [PriceRow(unit_price=Decimal("12.50")), PriceView(unit_price=12.5)],
    ids=["persistence-model", "declared-model"],
)
async def test_results_are_serialized_as_the_declared_model(
    returned: BaseModel,
) -> None:
    router = Router(namespace="catalog")

    @router.ws.method()
    async def price() -> PriceView:
        return returned  # type: ignore[return-value]  # Handlers may return rows.

    service = ServiceDefinition()
    service.socket("/catalog", groups=[group_of(router)], name="catalog")

    async with WebSocketTestClient(app_for(service), "/catalog") as client:
        result = await client.request("catalog.price")

    assert result == {"unitPrice": 12.5}
