from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from dishka import Provider, Scope, provide
from dishka.exceptions import NoFactoryError
from fastapi import APIRouter, FastAPI

from fastapi_canon import Application, Feature, Scoped
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration, ProviderContext
from fastapi_canon.integrations.opentelemetry import Telemetry


@dataclass(frozen=True)
class Greeting:
    text: str


class Resource:
    pass


class GreetingProvider(Provider):
    scope = Scope.APP

    @provide
    def greeting(self) -> Greeting:
        return Greeting("real")


class FakeGreetingProvider(Provider):
    scope = Scope.APP

    @provide
    def greeting(self) -> Greeting:
        return Greeting("fake")


class GreetingIntegration(Integration):
    def providers(self, context: ProviderContext) -> Sequence[Provider]:
        return (GreetingProvider(),)


class ScopedGreetingProvider(Provider):
    @provide(scope=Scope.REQUEST)
    def greeting(self) -> Greeting:
        return Greeting("scoped")


def _finalized_resource(events: list[str]) -> Provider:
    async def resource() -> AsyncIterator[Resource]:
        yield Resource()
        events.append("finalized")

    provider = Provider(scope=Scope.APP)
    provider.provide(resource)
    return provider


async def test_container_resolves_feature_and_integration_bindings() -> None:
    telemetry = Telemetry.disabled()
    composition = Application(
        features=[Feature(name="greetings", providers=[GreetingProvider])],
        integrations=[telemetry],
    )

    async with composition.container() as container:
        greeting = await container.get(Greeting)
        configured = await container.get(Telemetry)

    assert greeting.text == "real"
    assert configured is telemetry


async def test_standalone_container_skips_http_router_preparation() -> None:
    def http_router() -> APIRouter:
        raise RuntimeError("HTTP configuration unavailable in this worker")

    composition = Application(
        features=[Feature(name="greetings", providers=[GreetingProvider])],
        router_factory=http_router,
    )
    async with composition.container() as container:
        assert (await container.get(Greeting)).text == "real"


async def test_container_applies_overrides() -> None:
    composition = Application(
        features=[Feature(name="greetings", providers=[GreetingProvider])]
    ).override(FakeGreetingProvider)

    async with composition.container() as container:
        greeting = await container.get(Greeting)

    assert greeting.text == "fake"


async def test_container_finalizes_app_resources_also_when_the_body_raises() -> None:
    events: list[str] = []
    composition = Application(
        features=[Feature(name="resources", providers=[_finalized_resource(events)])]
    )

    async with composition.container() as container:
        await container.get(Resource)
    assert events == ["finalized"]

    with pytest.raises(RuntimeError, match="body failed"):
        async with composition.container() as container:
            await container.get(Resource)
            raise RuntimeError("body failed")
    assert events == ["finalized", "finalized"]


async def test_invalid_graph_fails_with_the_build_error() -> None:
    composition = Application(
        features=[Feature(name="greetings", providers=[FakeGreetingProvider])],
        integrations=[GreetingIntegration()],
    )
    with pytest.raises(FeatureConfigurationError) as built:
        composition.build(FastAPI())

    with pytest.raises(FeatureConfigurationError) as opened:
        async with composition.container():
            pass

    assert str(opened.value) == str(built.value)
    assert "canon.providers.E006" in str(opened.value)


async def test_composition_builds_its_own_container_after_a_standalone_one() -> None:
    events: list[str] = []
    composition = Application(
        features=[Feature(name="resources", providers=[_finalized_resource(events)])]
    )

    async with composition.container() as container:
        standalone = await container.get(Resource)
    app = composition.build(FastAPI())
    async with app.router.lifespan_context(app):
        installed = await app.state.dishka_container.get(Resource)

    assert installed is not standalone
    assert events == ["finalized", "finalized"]


async def test_container_does_not_enter_feature_lifespans() -> None:
    entered: list[str] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        entered.append("feature")
        yield

    composition = Application(
        features=[Feature(name="work", providers=[GreetingProvider], lifespan=lifespan)]
    )

    async with composition.container() as container:
        await container.get(Greeting)

    assert entered == []


async def test_composition_without_providers_yields_an_empty_container() -> None:
    async with Application().container() as container:
        with pytest.raises(NoFactoryError):
            await container.get(Greeting)


async def test_service_scope_works_with_the_standalone_container() -> None:
    composition = Application(
        features=[Feature(name="greetings", providers=[ScopedGreetingProvider])]
    )

    async with composition.container() as container:
        scope = await container.get(Scoped[Greeting])
        async with scope.open() as greeting:
            text = greeting.text

    assert text == "scoped"


async def test_run_closes_app_resources_when_the_use_case_fails() -> None:
    events: list[str] = []

    @dataclass(frozen=True)
    class Fail:
        resource: Resource

        async def __call__(self) -> None:
            raise ValueError("use case failed")

    provider = _finalized_resource(events)
    provider.provide(Fail, scope=Scope.REQUEST)
    composition = Application(features=[Feature(name="work", providers=[provider])])

    with pytest.raises(ValueError, match="use case failed"):
        await composition.run(Fail)

    assert events == ["finalized"]
