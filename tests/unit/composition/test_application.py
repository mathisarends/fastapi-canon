from collections.abc import Callable
from inspect import Parameter, signature
from typing import Any, assert_type

import pytest
from dishka import Provider, Scope
from dishka.exceptions import NoFactoryError
from fastapi import FastAPI

from fastapi_canon import Application, Feature, WebSocket, Worker
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration, IntegrationPart


@pytest.mark.parametrize(
    ("target", "public"),
    [
        pytest.param(Feature, "IntegrationPart", id="feature"),
        pytest.param(Application, "Integration", id="app"),
        pytest.param(Application.for_test, "Integration", id="test"),
        pytest.param(Worker, "Integration", id="worker"),
    ],
)
def test_explicit_integration_signatures(
    target: Callable[..., object], public: str
) -> None:
    parameters = signature(target).parameters
    assert parameters["integrations"].kind is Parameter.KEYWORD_ONLY
    assert f"Sequence[{public}]" in str(parameters["integrations"].annotation)
    removed = {
        "database",
        "telemetry",
        "logging",
        "request_logging",
        "mcp",
        "webrtc",
        "tables",
        "instrumentation",
        "mcp_mounts",
    }
    assert removed.isdisjoint(parameters)
    assert all(item.kind is not Parameter.VAR_KEYWORD for item in parameters.values())


def test_overrides_are_only_added_to_an_existing_composition() -> None:
    assert "overrides" not in signature(Application).parameters
    assert Application().overrides == ()


def test_override_extends_a_test_fixture_without_mutating_it() -> None:
    initial = Provider()
    extra = Provider()
    feature = Feature(name="accounts")
    original = Application(features=[feature])
    base = original.override(initial)
    selected = base.override(extra).for_test(features=[feature])
    assert (
        selected.overrides
        == base.for_test(features=[feature]).override(extra).overrides
        == (initial, extra)
    )
    assert base.overrides == (initial,)
    assert original.overrides == ()


def test_integration_types_and_defaults() -> None:
    options = Application(websocket=WebSocket())
    feature = Feature(name="orders")
    assert_type(options.websocket, WebSocket | None)
    assert_type(options.integrations, tuple[Integration, ...])
    assert_type(feature.integrations, tuple[IntegrationPart, ...])
    assert isinstance(options.websocket, WebSocket)
    assert signature(Feature).parameters["integrations"].default == ()
    assert signature(Application).parameters["integrations"].default == ()
    assert signature(Application.for_test).parameters["integrations"].default is None


def test_applying_signature_defaults_keeps_inherited_settings() -> None:
    feature = Feature(name="orders")
    composition = Application(features=[feature])
    bound = signature(composition.for_test).bind(features=["orders"])
    bound.apply_defaults()
    assert composition.for_test(**bound.kwargs).features == (feature,)


class DescribeUseCase:
    async def __call__(self, feature: str, /, *, use_case: str) -> str:
        return f"{feature}.{use_case}"


async def test_run_preserves_the_use_case_signature() -> None:
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(DescribeUseCase)
    composition = Application(features=[Feature(name="catalog", providers=[provider])])

    result = await composition.run(DescribeUseCase, "users", use_case="seed")

    assert_type(result, str)
    assert result == "users.seed"


async def test_run_requires_a_registered_use_case() -> None:
    with pytest.raises(NoFactoryError):
        await Application().run(DescribeUseCase, "users", use_case="seed")


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param({}, ("FastAPI", "0.1.0"), id="unnamed"),
        pytest.param({"name": "shop"}, ("shop", "0.1.0"), id="named"),
        pytest.param(
            {"name": "shop", "version": "2.1"}, ("shop", "2.1"), id="versioned"
        ),
    ],
)
def test_build_describes_the_app_it_creates(
    options: dict[str, Any], expected: tuple[str, str]
) -> None:
    app = Application(**options).build()
    assert (app.title, app.version) == expected


def test_application_names_the_replacement_of_each_removed_argument() -> None:
    create: Any = Application
    with pytest.raises(FeatureConfigurationError) as raised:
        create("shop", outer_middleware=[])
    assert str(raised.value) == (
        "Application takes only keyword arguments. "
        "Use name=, version= and environment=.\n"
        "Application no longer takes outer_middleware=. "
        "Move its entries to the front of middleware=."
    )


@pytest.mark.parametrize("field", ["version", "environment"])
def test_application_metadata_requires_a_name(field: str) -> None:
    options: dict[str, Any] = {field: "test"}
    with pytest.raises(FeatureConfigurationError, match="requires name"):
        Application(**options)


def test_build_keeps_the_metadata_of_an_app_it_receives() -> None:
    app = FastAPI(title="Storefront", version="7")
    assert Application(name="shop").build(app) is app
    assert (app.title, app.version) == ("Storefront", "7")


def test_derived_applications_keep_the_grace_period() -> None:
    application = Application(features=[Feature(name="shop")], grace_seconds=30)
    assert application.override(Provider()).grace_seconds == 30
    assert application.for_test(features=["shop"]).grace_seconds == 30
