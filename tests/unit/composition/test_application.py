import re
from collections.abc import Callable
from inspect import Parameter, signature
from typing import assert_type

import pytest
from dishka import Provider, Scope
from dishka.exceptions import NoFactoryError
from fastapi import FastAPI

from fastapi_canon import Application, Feature, Service, WebSocket
from fastapi_canon.composition import inputs
from fastapi_canon.integrations import (
    Database,
    Instrumentation,
    Mcp,
    McpMount,
    Telemetry,
    WebRTC,
)


@pytest.mark.parametrize(
    ("target", "names"),
    [
        (
            Feature,
            (
                "tables",
                "instrumentation",
                "mcp_mounts",
                "raises",
                "integrations",
            ),
        ),
        (
            Application,
            (
                "database",
                "telemetry",
                "mcp",
                "webrtc",
                "integrations",
                "background",
                "grace_seconds",
                "prefix",
                "router_factory",
            ),
        ),
        (
            Application.for_test,
            ("database", "telemetry", "mcp", "webrtc", "integrations"),
        ),
    ],
)
def test_integration_settings_are_discoverable(
    target: Callable[..., object], names: tuple[str, ...]
) -> None:
    parameters = signature(target).parameters
    assert set(names) <= parameters.keys()
    assert all(parameters[name].kind is Parameter.KEYWORD_ONLY for name in names)
    assert all(parameters[name].annotation is not Parameter.empty for name in names)
    assert all(item.kind is not Parameter.VAR_KEYWORD for item in parameters.values())


@pytest.mark.parametrize(
    ("target", "types"),
    [
        (
            Application,
            {
                "websocket": "WebSocket",
                "database": "Database",
                "mcp": "Mcp",
                "webrtc": "WebRTC",
                "telemetry": "Telemetry",
            },
        ),
        (
            Application.for_test,
            {
                "database": "Database",
                "mcp": "Mcp",
                "webrtc": "WebRTC",
                "telemetry": "Telemetry",
            },
        ),
        (Feature, {"mcp_mounts": "McpMount", "instrumentation": "Instrumentation"}),
    ],
)
def test_integration_parameters_name_the_public_types(
    target: Callable[..., object], types: dict[str, str]
) -> None:
    parameters = signature(target).parameters
    assert types.keys() <= parameters.keys()
    for name, public in types.items():
        assert public in re.findall(r"\w+", str(parameters[name].annotation))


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


def test_composition_keeps_concrete_integration_types() -> None:
    for declaration in (
        WebSocket,
        Database,
        Telemetry,
        Mcp,
        McpMount,
        Instrumentation,
        WebRTC,
    ):
        reference = getattr(inputs, declaration.__name__)
        assert reference.__forward_module__ == declaration.__module__
        assert reference.__forward_arg__ == declaration.__name__

    options = Application(websocket=WebSocket())
    feature = Feature(name="orders")
    assert_type(options.websocket, WebSocket | None)
    assert_type(options.mcp, Mcp | None)
    assert_type(options.database, Database | None)
    assert_type(options.telemetry, Telemetry | None)
    assert_type(options.webrtc, WebRTC | None)
    assert_type(feature.mcp_mounts, tuple[McpMount, ...])
    assert_type(feature.instrumentation, tuple[type | Instrumentation, ...])
    assert isinstance(options.websocket, WebSocket)


def test_settings_distinguish_inherited_and_explicit_defaults() -> None:
    assert signature(Feature).parameters["tables"].default == ()
    assert signature(Application).parameters["database"].default is None
    assert signature(Application).parameters["prefix"].default == ""
    assert signature(Application.for_test).parameters["database"].default is not None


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
    ("service", "expected"),
    [
        pytest.param(None, ("FastAPI", "0.1.0"), id="unnamed"),
        pytest.param("shop", ("shop", "0.1.0"), id="named"),
        pytest.param(
            Service(name="shop", version="2.1"), ("shop", "2.1"), id="versioned"
        ),
    ],
)
def test_build_names_the_app_it_creates_after_the_service(
    service: Service | str | None, expected: tuple[str, str]
) -> None:
    app = Application(service).build()
    assert (app.title, app.version) == expected


def test_build_keeps_the_metadata_of_an_app_it_receives() -> None:
    app = FastAPI(title="Storefront", version="7")
    assert Application("shop").build(app) is app
    assert (app.title, app.version) == ("Storefront", "7")


def test_derived_applications_keep_the_grace_period() -> None:
    application = Application(features=[Feature(name="shop")], grace_seconds=30)
    assert application.override(Provider()).grace_seconds == 30
    assert application.for_test(features=["shop"]).grace_seconds == 30
