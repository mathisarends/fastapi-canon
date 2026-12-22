from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from functools import partial

from dishka import Provider
from fastapi import APIRouter
from starlette.middleware import Middleware

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import AppOptions, Integration
from fastapi_canon.logging import Logging
from fastapi_canon.routing.api_router import Router
from fastapi_canon.service import Service, as_service

from .background import Background, BackgroundPlan
from .bundle import Bundle
from .feature import ErrorOptions, Feature


@dataclass(frozen=True, slots=True, init=False)
class CompositionConfig:
    features: tuple[Feature | Bundle, ...]
    bundles: tuple[Bundle, ...] = field(init=False, repr=False, compare=False)
    all_features: tuple[Feature, ...] = field(init=False, repr=False)
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None
    integrations: AppOptions
    service: Service | None
    logging: Logging | None
    request_logging: bool
    overrides: tuple[Provider | Callable[[], Provider], ...]
    middleware: tuple[Middleware, ...]


def background_plan(composition: CompositionConfig) -> BackgroundPlan:
    groups: list[Background] = []
    for feature in composition.all_features:
        groups.extend(feature.background)
    return BackgroundPlan(groups)


def logging_context(
    config: Logging | None, service: Service | None
) -> AbstractContextManager[None]:
    if config is None or service is None:
        return nullcontext()
    from fastapi_canon.logging import activate_logging

    return activate_logging(config, service=service)


def composition_service(
    value: Service | str | None, logging: Logging | None
) -> Service | None:
    if logging is not None and not isinstance(logging, Logging):
        raise FeatureConfigurationError("logging must be Logging or None")
    if value is not None:
        return as_service(value)
    if logging is not None:
        raise FeatureConfigurationError(
            "Composition requires service when logging is enabled"
        )
    return None


def error_options(value: ErrorOptions | None) -> ErrorOptions:
    raw_value: object = value
    if raw_value is None:
        return ErrorOptions()
    if not isinstance(raw_value, ErrorOptions):
        msg = "errors must be an ErrorOptions instance or None"
        raise FeatureConfigurationError(msg)
    return raw_value


def app_integrations(value: object) -> AppOptions:
    if value is None:
        return AppOptions()
    if not isinstance(value, AppOptions):
        raise FeatureConfigurationError("integrations must be AppIntegrations")
    return value


def default_integrations(
    integrations: AppOptions, features: Sequence[Feature]
) -> AppOptions:
    enabled = {type(item) for item in integrations.enabled}
    requested: dict[type[Integration], None] = {}
    for feature in features:
        requested.update(
            dict.fromkeys(part.integration for part in feature.integrations.parts)
        )
    defaults = tuple(
        kind() for kind in requested if kind.auto_enable and kind not in enabled
    )
    if not defaults:
        return integrations
    return AppOptions((*integrations.enabled, *defaults))


def root_factory(
    *, prefix: str = "", router_factory: Callable[[], APIRouter] | None = None
) -> Callable[[], APIRouter] | None:
    raw_router_factory: object = router_factory
    if raw_router_factory is not None and not callable(raw_router_factory):
        msg = "router_factory must be callable or None"
        raise FeatureConfigurationError(msg)
    if (
        not isinstance(prefix, str)
        or (prefix and not prefix.startswith("/"))
        or prefix.endswith("/")
    ):
        raise FeatureConfigurationError(
            "prefix must be empty or start with '/' without a trailing '/'"
        )
    if prefix:
        if router_factory is not None:
            raise FeatureConfigurationError("Use either prefix or router_factory")
        return partial(Router, prefix=prefix)
    return router_factory
