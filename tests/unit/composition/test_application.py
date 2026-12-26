import re
from collections.abc import Callable
from inspect import Parameter, signature
from typing import assert_type

import pytest
from dishka import Provider, Scope
from dishka.exceptions import NoFactoryError

from fastapi_canon import Composition, Feature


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
                "jobs",
                "integrations",
            ),
        ),
        (
            Composition,
            (
                "database",
                "telemetry",
                "mcp",
                "webrtc",
                "integrations",
                "prefix",
                "router_factory",
            ),
        ),
        (
            Composition.for_test,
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
            Composition,
            {
                "websocket": "WebSocket",
                "database": "Database",
                "mcp": "Mcp",
                "webrtc": "WebRTC",
                "telemetry": "Telemetry",
            },
        ),
        (
            Composition.for_test,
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
    assert "overrides" not in signature(Composition).parameters
    assert Composition().overrides == ()


def test_override_extends_a_test_fixture_without_mutating_it() -> None:
    initial = Provider()
    extra = Provider()
    feature = Feature(name="accounts")
    original = Composition(features=[feature])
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
    from fastapi_canon import WebSocket
    from fastapi_canon.composition import inputs
    from fastapi_canon.integrations import (
        Database,
        Instrumentation,
        Mcp,
        McpMount,
        Telemetry,
        WebRTC,
    )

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

    options = Composition(websocket=WebSocket())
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
    assert signature(Composition).parameters["database"].default is None
    assert signature(Composition).parameters["prefix"].default == ""
    assert signature(Composition.for_test).parameters["database"].default is not None


def test_applying_signature_defaults_keeps_inherited_settings() -> None:
    feature = Feature(name="orders")
    composition = Composition(features=[feature])
    bound = signature(composition.for_test).bind(features=["orders"])
    bound.apply_defaults()
    assert composition.for_test(**bound.kwargs).features == (feature,)


class DescribeUseCase:
    async def __call__(self, feature: str, /, *, use_case: str) -> str:
        return f"{feature}.{use_case}"


async def test_run_preserves_the_use_case_signature() -> None:
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(DescribeUseCase)
    composition = Composition(features=[Feature(name="catalog", providers=[provider])])

    result = await composition.run(DescribeUseCase, "users", use_case="seed")

    assert_type(result, str)
    assert result == "users.seed"


async def test_run_requires_a_registered_use_case() -> None:
    with pytest.raises(NoFactoryError):
        await Composition().run(DescribeUseCase, "users", use_case="seed")
