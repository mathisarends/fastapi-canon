from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from functools import cache
from importlib.metadata import EntryPoint, entry_points
from threading import Lock
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from fastapi_canon.errors import FeatureConfigurationError

from .declarations import Telemetry

if TYPE_CHECKING:
    from dishka import Provider

    from .declarations import (
        ResourceInstrumentation,
    )

RESOURCE_GROUP = "fastapi_canon.telemetry_resources"

_OWNERS: WeakKeyDictionary[object, bool] = WeakKeyDictionary()
_LOCK = Lock()


@contextmanager
def claim_resource(resource: object) -> Iterator[None]:
    with _LOCK:
        if resource in _OWNERS:
            raise FeatureConfigurationError(
                "this resource already has Canon instrumentation"
            )
        _OWNERS[resource] = True
    try:
        yield
    finally:
        with _LOCK:
            del _OWNERS[resource]


def is_claimed(resource: object) -> bool:
    with _LOCK:
        return resource in _OWNERS


def default_resources() -> tuple[ResourceInstrumentation, ...]:
    adapters = []
    for entry in _entries():
        try:
            adapters.append(entry.load()())
        except ModuleNotFoundError:
            continue
    return tuple(adapters)


@cache
def _entries() -> tuple[EntryPoint, ...]:
    return tuple(sorted(entry_points(group=RESOURCE_GROUP), key=lambda item: item.name))


def resource_providers(
    providers: tuple[Provider, ...],
    adapters: Sequence[ResourceInstrumentation],
) -> tuple[Provider, ...]:
    from dishka import Provider  # noqa: PLC0415 -- load the optional dependency only when used

    targets: dict[tuple[str, type[Any]], ResourceInstrumentation] = {}
    for provider in providers:
        for factory in provider.factories:
            provided = factory.provides.type_hint
            if not isinstance(provided, type):
                continue
            adapter = next((item for item in adapters if item.accepts(provided)), None)
            if adapter is not None:
                targets.setdefault((provider.component or "", provided), adapter)
    decorators = []
    for (component, provided), adapter in targets.items():
        decorator = Provider(component=component)
        decorator.decorate(_decorator(provided, adapter), provides=provided)
        decorators.append(decorator)
    return tuple(decorators)


def _decorator(provided: type[Any], adapter: ResourceInstrumentation) -> Any:
    def instrument(resource: Any, telemetry: Telemetry) -> Iterator[Any]:
        with adapter.instrument(resource, telemetry):
            yield resource

    instrument.__annotations__ = {
        "resource": provided,
        "telemetry": Telemetry,
        "return": Iterator[provided],  # type: ignore[valid-type]  # Dishka reads this runtime-built annotation.
    }
    return instrument
