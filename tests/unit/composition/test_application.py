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
