from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    Scoped,
    authenticated,
)
from fastapi_canon.errors import (
    CanonStateError,
    ConfigurationError,
    ContainerUnavailableError,
)
from fastapi_canon.testing import Services, running


class LoginRequired(Exception):
    pass


login_required = Error(error=LoginRequired, status=401, code="login_required")


@dataclass(frozen=True)
class Identity:
    id: int


class Authentication:
    def identify(self, token: str | None) -> Identity:
        if token != "Bearer secret":
            raise LoginRequired
        return Identity(id=7)


class OrderRepository:
    def __init__(self) -> None:
        self.orders: dict[int, list[str]] = {1: ["tea"], 7: ["coffee"]}


class Orders:
    def __init__(self, repository: OrderRepository, identity: Identity) -> None:
        self._orders = repository.orders[identity.id]

    def list(self) -> list[str]:
        return self._orders


class CountOrders:
    def __init__(self, orders: Orders) -> None:
        self._orders = orders

    async def __call__(self) -> int:
        return len(self._orders.list())


class Clock:
    def __init__(self) -> None:
        self.events: list[str] = []


class OrderProvider(Provider):
    authentication = provide(Authentication, scope=Scope.APP)
    repository = provide(OrderRepository, scope=Scope.APP)
    clock = provide(Clock, scope=Scope.APP)
    orders = provide(Orders, scope=Scope.REQUEST)
    count_orders = provide(CountOrders, scope=Scope.REQUEST)


@authenticated(denied=login_required)
async def signed_in(
    connection: HTTPConnection, authentication: Inject[Authentication]
) -> Identity:
    return authentication.identify(connection.headers.get("authorization"))


router = Router(prefix="/orders", requires=signed_in)


@router.get("")
async def list_orders(orders: Inject[Orders]) -> list[str]:
    return orders.list()


@asynccontextmanager
async def ticking(clock: Inject[Clock]) -> AsyncIterator[None]:
    clock.events.append("started")
    try:
        yield
    finally:
        clock.events.append("stopped")


composition = Application(
    features=[
        Feature(
            name="orders",
            routers=[router],
            providers=[OrderProvider],
            lifespan=ticking,
        )
    ]
)


@pytest.fixture
def app() -> FastAPI:
    return composition.build(FastAPI())


@pytest.fixture
async def services(app: FastAPI) -> AsyncIterator[Services]:
    async with running(app) as started:
        yield started


async def test_a_running_app_serves_http_services_and_a_signed_in_user() -> None:
    app = composition.override(signed_in.returning(Identity(id=1))).build(FastAPI())

    async with running(app) as services:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/orders")).json() == ["tea"]

        repository = await services.get(OrderRepository)
        repository.orders[7].append("milk")

        async with services.request(Identity(id=7)) as request:
            orders = await request.get(Orders)
            assert orders.list() == ["coffee", "milk"]


async def test_running_enters_the_lifespan_and_closes_it(app: FastAPI) -> None:
    async with running(app) as services:
        clock = await services.get(Clock)
        assert clock.events == ["started"]
    assert clock.events == ["started", "stopped"]


async def test_a_failing_body_still_stops_the_app(app: FastAPI) -> None:
    with pytest.raises(RuntimeError, match="body failed"):
        async with running(app) as services:
            clock = await services.get(Clock)
            raise RuntimeError("body failed")
    assert clock.events == ["started", "stopped"]
    async with running(app) as services:
        assert (await services.get(Clock)).events == ["started"]


async def test_an_app_cannot_run_twice_at_once(app: FastAPI) -> None:
    async with running(app) as services:
        clock = await services.get(Clock)
        with pytest.raises(CanonStateError, match="already running"):
            async with running(app):
                pytest.fail("The second block must not start")
        assert await services.get(Clock) is clock
        assert clock.events == ["started"]


async def test_each_request_scope_builds_its_own_services(services: Services) -> None:
    async with (
        services.request(Identity(id=1)) as first,
        first.request(Identity(id=7)) as second,
    ):
        assert (await first.get(Orders)).list() == ["tea"]
        assert (await second.get(Orders)).list() == ["coffee"]
        assert await first.get(Orders) is await first.get(Orders)
        assert await first.get(Orders) is not await second.get(Orders)


async def test_scoped_use_cases_act_as_the_signed_in_user(services: Services) -> None:
    async with services.request(Identity(id=7)) as request:
        counts = await request.get(Scoped[CountOrders])
        async with counts.open() as count_orders:
            assert await count_orders() == 1


async def test_a_request_scope_without_its_gate_value_names_the_gate(
    services: Services,
) -> None:
    async with services.request() as request:
        with pytest.raises(ConfigurationError, match="No gate supplies Identity"):
            await request.get(Orders)


async def test_a_value_no_gate_supplies_is_rejected(services: Services) -> None:
    with pytest.raises(
        ConfigurationError, match="No gate of this application supplies Clock"
    ):
        async with services.request(Clock()):
            pytest.fail("The request scope must not open")


async def test_an_app_without_providers_has_no_services() -> None:
    async with running(FastAPI()) as services:
        with pytest.raises(ContainerUnavailableError, match="has no services"):
            await services.get(Clock)
