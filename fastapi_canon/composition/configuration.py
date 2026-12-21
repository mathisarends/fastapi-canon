from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field

from dishka import Provider
from fastapi import APIRouter
from starlette.middleware import Middleware

from fastapi_canon.composition.background import BackgroundPlan
from fastapi_canon.composition.bundle import Bundle
from fastapi_canon.composition.feature import ErrorOptions, Feature
from fastapi_canon.integration import Integration
from fastapi_canon.logging import Logging
from fastapi_canon.service import Service


@dataclass(frozen=True, slots=True, init=False)
class CompositionConfig:
    bundles: tuple[Bundle, ...]
    features: tuple[Feature, ...]
    all_features: tuple[Feature, ...] = field(init=False, repr=False)
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None
    integrations: tuple[Integration, ...]
    service: Service | None
    logging: Logging | None
    request_logging: bool
    overrides: tuple[Provider | Callable[[], Provider], ...]
    middleware: tuple[Middleware, ...]
    outer_middleware: tuple[Middleware, ...]


def background_plan(composition: CompositionConfig) -> BackgroundPlan:
    return BackgroundPlan(
        group for feature in composition.all_features for group in feature.background
    )


def logging_context(
    config: Logging | None, service: Service | None
) -> AbstractContextManager[None]:
    if config is None or service is None:
        return nullcontext()
    return config.activate(service=service)
