import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest
from dishka import AnyOf, Provider, Scope, make_async_container, provide
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon import Application, Feature, inspect_app
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.opentelemetry import (
    Instrumentation,
    SdkProviders,
    Telemetry,
)
from tests.fixtures.telemetry import SpanCapture


class Resource:
    def __init__(self, telemetry: Telemetry) -> None:
        self.telemetry = telemetry


def test_composition_binds_borrowed_configuration_per_app_and_component() -> None:
    closed: list[Telemetry] = []

    class Resources(Provider):
        @provide(scope=Scope.APP)
        async def resource(self, telemetry: Telemetry) -> AsyncIterator[Resource]:
            yield Resource(telemetry)
            closed.append(telemetry)

    shared = Feature(
        name="resources", providers=[Resources(), Resources(component="billing")]
    )
    with SpanCapture() as first, SpanCapture() as second:
        first_options = Telemetry(
            sdk=SdkProviders(tracer_provider=first.provider), logs=False
        )
        second_options = Telemetry(
            sdk=SdkProviders(tracer_provider=second.provider), tracing=False, logs=False
        )
        first_app = Application(features=(shared,), integrations=[first_options]).build(
            FastAPI()
        )
        second_app = Application(
            features=(shared,), integrations=[second_options]
        ).build(FastAPI())
        disabled = Application(
            features=(shared,),
            integrations=[Telemetry.disabled()],
        ).build(FastAPI())

        async def run() -> None:
            async with (
                asyncio.timeout(5),
                first_app.router.lifespan_context(first_app),
                second_app.router.lifespan_context(second_app),
                disabled.router.lifespan_context(disabled),
            ):
                one = await first_app.state.dishka_container.get(Resource)
                named = await first_app.state.dishka_container.get(
                    Resource, component="billing"
                )
                two = await second_app.state.dishka_container.get(Resource)
                off = await disabled.state.dishka_container.get(Resource)
                assert one.telemetry is named.telemetry is first_options
                assert two.telemetry is second_options
                assert off.telemetry == Telemetry.disabled()
                assert not off.telemetry.tracing and not off.telemetry.metrics
                assert one is await first_app.state.dishka_container.get(Resource)

        asyncio.run(run())
        assert len(closed) == 4
        with first.provider.get_tracer("owner").start_as_current_span("still-owned"):
            pass
        assert first.one("still-owned").name == "still-owned"
        assert not second.spans


def test_standalone_dishka_configuration_is_explicit_and_reusable() -> None:
    dependencies = Provider()
    dependencies.provide(Resource, scope=Scope.APP)
    options = Telemetry.disabled()

    async def run() -> tuple[Resource, Telemetry]:
        container = make_async_container(dependencies, options.provider())
        try:
            async with asyncio.timeout(5):
                assert (await container.get(Resource)).telemetry is options
                return await container.get(Resource), await container.get(Telemetry)
        finally:
            await container.close()

    resource, resolved = asyncio.run(run())
    assert resource.telemetry is resolved is options


def test_composition_rejects_a_second_telemetry_binding() -> None:
    with pytest.raises(FeatureConfigurationError, match="Telemetry is reserved"):
        Application(
            features=(
                Feature(name="duplicate", providers=[Telemetry.disabled().provider()]),
            ),
            integrations=[Telemetry.disabled()],
        ).build(FastAPI())


class Orders:
    async def place(self) -> None:
        pass


class Quotes:
    async def latest(self) -> None:
        pass


class MarketQuotes(Quotes):
    pass


class Clock:
    def now(self) -> int:
        return 0


def _trading(**options: Any) -> tuple[Feature, Feature]:
    ports = Provider(scope=Scope.APP)
    ports.provide_all(Orders, Quotes, Clock)
    billing = Provider(scope=Scope.APP, component="billing")
    billing.provide(Orders)
    return (
        Feature(name="trading", providers=[ports], **options),
        Feature(name="billing", providers=[billing]),
    )


def test_inspect_lists_provided_async_ports_without_instrumentation() -> None:
    app = Application(
        features=_trading(integrations=[Instrumentation(Orders)]),
        integrations=[Telemetry.disabled()],
    ).build(FastAPI())

    trading, billing = inspect_app(app).features

    assert trading.uninstrumented_ports == (f"{__name__}.Quotes",)
    assert billing.uninstrumented_ports == (f"{__name__}.Orders",)


def test_inspect_reports_none_without_telemetry() -> None:
    app = Application(features=_trading()).build(FastAPI())

    assert [feature.uninstrumented_ports for feature in inspect_app(app).features] == [
        None,
        None,
    ]


def test_inspect_leaves_out_classes_from_installed_libraries() -> None:
    library = Provider(scope=Scope.APP)
    library.provide(lambda: AsyncSession(), provides=AsyncSession)
    library.provide(lambda: asyncio.Event(), provides=asyncio.Event)
    library.provide(Quotes)
    feature = Feature(name="trading", providers=[library])
    app = Application(features=[feature], integrations=[Telemetry()]).build(FastAPI())

    assert inspect_app(app).features[0].uninstrumented_ports == (f"{__name__}.Quotes",)


def test_inspect_lists_the_ports_of_an_installed_application(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = tmp_path / "site-packages"
    installed.mkdir()
    (installed / "installed_shop.py").write_text(
        dedent("""
        from dishka import Provider, Scope, provide

        class Quotes:
            async def latest(self) -> None:
                pass

        class ShopProvider(Provider):
            quotes = provide(Quotes, scope=Scope.APP)
    """),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(installed)
    shop = import_module("installed_shop")
    feature = Feature(name="shop", providers=[shop.ShopProvider])
    app = Application(features=[feature], integrations=[Telemetry()]).build(FastAPI())

    assert inspect_app(app).features[0].uninstrumented_ports == (
        "installed_shop.Quotes",
    )


class Unreadable:
    def __get__(self, instance: object, owner: type | None = None) -> None:
        raise RuntimeError("not configured")


class LazyQuotes:
    settings = Unreadable()

    async def latest(self) -> None:
        pass

    @staticmethod
    async def refresh() -> None:
        pass


def test_build_does_not_evaluate_descriptors_of_provided_classes() -> None:
    ports = Provider(scope=Scope.APP)
    ports.provide(LazyQuotes)
    feature = Feature(name="trading", providers=[ports])
    app = Application(features=[feature], integrations=[Telemetry()]).build(FastAPI())

    assert inspect_app(app).features[0].uninstrumented_ports == (
        f"{__name__}.LazyQuotes",
    )


def test_inspect_skips_the_source_of_an_instrumented_alias() -> None:
    ports = Provider(scope=Scope.APP)
    ports.provide(MarketQuotes, provides=AnyOf[MarketQuotes, Quotes])
    feature = Feature(
        name="trading", providers=[ports], integrations=[Instrumentation(Quotes)]
    )
    app = Application(features=[feature], integrations=[Telemetry()]).build(FastAPI())

    assert inspect_app(app).features[0].uninstrumented_ports == ()


class QuoteResources:
    def accepts(self, provided: type[Any]) -> bool:
        return provided is Quotes

    @contextmanager
    def instrument(self, resource: Any, telemetry: Telemetry) -> Iterator[None]:
        yield


def test_inspect_skips_resources_that_telemetry_instruments() -> None:
    telemetry = Telemetry(logs=False, resources=[QuoteResources()])
    app = Application(features=_trading(), integrations=[telemetry]).build(FastAPI())

    trading, _ = inspect_app(app).features

    assert trading.uninstrumented_ports == (f"{__name__}.Orders",)
