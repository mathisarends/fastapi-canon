import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager

import pytest
from dishka import Provider, Scope, collect, provide
from pydantic import ValidationError
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope as ASGIScope, Send

from fastapi_canon import (
    Application,
    Background,
    Feature,
    Inject,
    Router,
    Scoped,
    gate,
    ref,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration, ProviderContext
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.settings import Settings
from fastapi_canon.references import FieldRef, field_references
from fastapi_canon.testing import running


class BillingSettings(Settings):
    canon_test_billing_key: str


class Billing:
    def __init__(self, settings: BillingSettings) -> None:
        self.settings = settings


class Gateway(Billing):
    pass


class Invoices:
    def __init__(self, billing: Billing) -> None:
        self.billing = billing


class BillingProvider(Provider):
    scope = Scope.APP
    billing = provide(Billing)
    gateway = provide(Gateway)
    gateways = collect(Gateway)
    invoices = provide(Invoices, scope=Scope.REQUEST)

    @provide
    def settings(self) -> BillingSettings:
        return BillingSettings()


def _http() -> Feature:
    router = Router()

    @router.get("/invoices")
    async def invoices(service: Inject[Invoices]) -> str:
        return service.billing.settings.canon_test_billing_key

    return Feature(name="projects", routers=[router])


def _scoped() -> Feature:
    router = Router()

    @router.get("/invoices")
    async def invoices(service: Inject[Scoped[Invoices]]) -> str:
        async with service.open() as opened:
            return opened.billing.settings.canon_test_billing_key

    return Feature(name="projects", routers=[router])


def _gate() -> Feature:
    @gate()
    async def paid(billing: Inject[Billing]) -> bool:
        return bool(billing.settings.canon_test_billing_key)

    router = Router(requires=paid)

    @router.get("/invoices")
    async def invoices() -> str:
        return "paid"

    return Feature(name="projects", routers=[router])


@gate()
async def _paid(billing: Inject[Billing]) -> bool:
    return bool(billing.settings.canon_test_billing_key)


def _open() -> Feature:
    router = Router()

    @router.get("/invoices")
    async def invoices() -> str:
        return "paid"

    return Feature(name="projects", routers=[router])


def _decorator() -> Feature:
    class Audited(Invoices):
        def __init__(self, invoices: Invoices) -> None:
            super().__init__(invoices.billing)

    provider = Provider(scope=Scope.REQUEST)
    provider.decorate(Audited, provides=Invoices)
    return Feature(name="projects", providers=[provider])


def _socket() -> Feature:
    router = Router()

    @router.ws.method()
    async def invoices(service: Inject[Invoices]) -> str:
        return service.billing.settings.canon_test_billing_key

    return Feature(name="projects", routers=[router])


def _mcp() -> Feature:
    router = Router()

    @router.mcp.tool()
    async def invoices(service: Inject[Invoices]) -> str:
        return service.billing.settings.canon_test_billing_key

    return Feature(name="projects", routers=[router])


def _lifespan() -> Feature:
    @asynccontextmanager
    async def lifespan(billing: Inject[Billing]) -> AsyncIterator[None]:
        pytest.fail(f"started with {billing}")
        yield

    return Feature(name="projects", lifespan=lifespan)


def _provider() -> Feature:
    def count(gateways: list[Gateway]) -> int:
        return len(gateways)

    provider = Provider(scope=Scope.APP)
    provider.provide(count)
    return Feature(name="projects", providers=[provider])


def _application(
    feature: Feature,
    *,
    background: Sequence[Background] = (),
    middleware: Sequence[Middleware] = (),
) -> Application:
    return Application(
        features=[Feature(name="billing", providers=[BillingProvider]), feature],
        integrations=[Mcp()],
        background=background,
        middleware=middleware,
    )


async def test_selected_feature_starts_without_unrelated_settings() -> None:
    application = _application(Feature(name="projects"))
    selected = application.for_test(features=["projects"])
    async with running(selected.build()) as services:
        with pytest.raises(ValidationError):
            await services.get(BillingSettings)
    async with selected.container() as container:
        with pytest.raises(ValidationError):
            await container.get(BillingSettings)


@pytest.mark.parametrize(
    "feature",
    [
        pytest.param(_http, id="http"),
        pytest.param(_scoped, id="scoped"),
        pytest.param(_gate, id="gate"),
        pytest.param(_socket, id="websocket"),
        pytest.param(_mcp, id="mcp"),
        pytest.param(_lifespan, id="lifespan"),
        pytest.param(_provider, id="provider"),
        pytest.param(_decorator, id="decorator"),
    ],
)
async def test_selected_feature_reports_settings_of_other_providers(
    feature: Callable[[], Feature],
) -> None:
    selected = _application(feature()).for_test(features=["projects"])
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with selected.container():
            pytest.fail("settings did not stop the container")


async def test_application_gate_reports_its_settings() -> None:
    application = Application(
        features=[_open(), Feature(name="billing", providers=[BillingProvider])],
        requires=_paid,
    )
    selected = application.for_test(features=["projects"])
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with selected.container():
            pytest.fail("settings did not stop the container")


async def test_root_router_gate_reports_its_settings() -> None:
    application = Application(
        features=[_open(), Feature(name="billing", providers=[BillingProvider])],
        router_factory=lambda: Router(requires=_paid),
    )
    selected = application.for_test(features=["projects"])
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with selected.container():
            pytest.fail("settings did not stop the container")


async def test_container_prepares_providers_once() -> None:
    created: list[str] = []

    def provider() -> Provider:
        created.append("provider")
        return BillingProvider()

    application = Application(
        features=[_open(), Feature(name="billing", providers=[provider])],
        integrations=[Mcp(middleware_factory=lambda _: created.append("mcp") or [])],
    )
    async with application.for_test(features=["projects"]).container():
        assert created == ["provider"]


async def test_selected_feature_reports_its_own_settings() -> None:
    application = _application(Feature(name="projects"))
    selected = application.for_test(features=["billing"])
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")


async def test_override_removes_the_settings_it_replaces() -> None:
    settings = BillingSettings(canon_test_billing_key="fake")
    fake = Provider(scope=Scope.REQUEST)
    fake.provide(lambda: Invoices(Billing(settings)), provides=Invoices)
    selected = _application(_http()).for_test(features=["projects"]).override(fake)
    async with running(selected.build()) as services, services.request() as request:
        assert (await request.get(Invoices)).billing.settings is settings


async def test_background_jobs_need_their_settings_only_when_they_run() -> None:
    jobs = Background()

    @jobs.every(seconds=60)
    async def remind(invoices: Inject[Invoices]) -> None:
        pytest.fail(f"started with {invoices}")

    application = _application(Feature(name="projects"), background=[jobs])
    selected = application.for_test(features=["projects"])
    async with running(selected.build(background=False)):
        pass
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")


class BillingMiddleware:
    def __init__(self, app: ASGIApp, billing: Inject[Billing]) -> None:
        self.app = app
        self.billing = billing

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


async def test_middleware_reports_its_settings() -> None:
    application = _application(
        Feature(name="projects"), middleware=[Middleware(BillingMiddleware)]
    )
    selected = application.for_test(features=["projects"])
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")


class Payments(Integration):
    def providers(self, context: ProviderContext) -> Sequence[Provider]:
        return (BillingProvider(),)


async def test_enabled_integration_reports_its_settings() -> None:
    application = Application(
        features=[Feature(name="projects")], integrations=[Payments()]
    )
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(application.for_test(features=["projects"]).build()):
            pytest.fail("settings did not stop startup")
    disabled = application.for_test(features=["projects"], integrations=[])
    async with running(disabled.build()):
        pass


class Ledger(Integration):
    @property
    def referenced_settings(self) -> tuple[FieldRef, ...]:
        return field_references([ref(BillingSettings).canon_test_billing_key])


@pytest.mark.parametrize(
    "integration",
    [
        pytest.param(Ledger(), id="declared"),
        pytest.param(
            Logging(level=ref(BillingSettings).canon_test_billing_key), id="logging"
        ),
    ],
)
async def test_integration_reports_the_settings_it_references(
    integration: Integration,
) -> None:
    application = Application(
        name="shop",
        features=[
            Feature(name="projects"),
            Feature(name="billing", providers=[BillingProvider]),
        ],
        integrations=[integration],
    )
    selected = application.for_test(features=["projects"])
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(selected.build()):
            pytest.fail("settings did not stop startup")
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with selected.container():
            pytest.fail("settings did not stop the container")
    disabled = application.for_test(features=["projects"], integrations=[])
    async with running(disabled.build()):
        pass


class LogSettings(Settings):
    canon_test_level: str = "DEBUG"


async def test_integration_references_leave_unrelated_settings_unchecked() -> None:
    logs = Provider(scope=Scope.APP)
    logs.provide(lambda: LogSettings(), provides=LogSettings)
    application = Application(
        name="shop",
        features=[
            Feature(name="projects"),
            Feature(name="logs", providers=[logs]),
            Feature(name="billing", providers=[BillingProvider]),
        ],
        integrations=[Logging(level=ref(LogSettings).canon_test_level)],
    )
    selected = application.for_test(features=["projects"])
    async with running(selected.build()):
        assert logging.getLogger("fastapi_canon").level == logging.DEBUG
    async with selected.container():
        assert logging.getLogger("fastapi_canon").level == logging.DEBUG


async def test_full_application_checks_every_settings_class() -> None:
    application = _application(Feature(name="projects"))
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with running(application.build()):
            pytest.fail("settings did not stop startup")
    with pytest.raises(FeatureConfigurationError, match="CANON_TEST_BILLING_KEY"):
        async with application.container():
            pytest.fail("settings did not stop the container")
