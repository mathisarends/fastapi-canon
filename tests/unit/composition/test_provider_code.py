import sys
from collections.abc import Callable
from functools import cache
from types import FunctionType

import pytest

from fastapi_canon.composition.provider_code import uses_type


class Target:
    pass


this = sys.modules[__name__]


def _direct() -> Target:
    return Target()


@cache
def _cached() -> Target:
    return Target()


def _through_functions() -> Target:
    return _cached()


def _through_module() -> object:
    return this.Target()


def _nested() -> Callable[[], Target]:
    return lambda: Target()


def _closure(model: type[Target]) -> Callable[[], Target]:
    return lambda: model()


def _both() -> object:
    return Target, this


class Loader:
    model = Target

    def read(self) -> Target:
        return self._load()

    def configured(self) -> Target:
        return self.model()

    def __call__(self) -> Target:
        return Target()

    @staticmethod
    def static() -> Target:
        return Target()

    @classmethod
    def build(cls) -> Target:
        return cls.static()

    def _load(self) -> Target:
        return Target()


def _through_class() -> Target:
    return Loader.build()


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(Target, id="class"),
        pytest.param(_direct, id="function"),
        pytest.param(_through_functions, id="cached-helper"),
        pytest.param(_through_module, id="module-attribute"),
        pytest.param(_nested, id="nested-code"),
        pytest.param(_closure(Target), id="closure"),
        pytest.param(Loader().read, id="method"),
        pytest.param(Loader().configured, id="instance-attribute"),
        pytest.param(Loader(), id="callable-instance"),
        pytest.param(staticmethod(_direct), id="staticmethod"),
        pytest.param(_through_class, id="classmethod"),
    ],
)
def test_finds_types_the_provider_code_uses(source: object) -> None:
    assert uses_type(source, Target)


def _recursive(depth: int) -> int:
    return _recursive(depth - 1) if depth else 0


def _annotated(target: Target) -> Target:
    return target


@pytest.mark.parametrize("source", [_recursive, _annotated, None])
def test_ignores_types_the_provider_code_does_not_use(source: object) -> None:
    assert not uses_type(source, Target)


def test_follows_functions_of_other_packages_only_to_their_own_types() -> None:
    other = type("Other", (), {"__module__": "other.settings"})
    namespace = {"Target": Target, "this": other, "__name__": "other.leases"}
    load = FunctionType(_both.__code__, namespace)

    def source() -> object:
        return load()

    assert not uses_type(source, Target)
    assert uses_type(source, other)
