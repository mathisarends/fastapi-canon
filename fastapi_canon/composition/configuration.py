from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass

from dishka import Provider
from fastapi import APIRouter
from starlette.middleware import Middleware

from fastapi_canon.composition.background import BackgroundPlan
from fastapi_canon.composition.feature import ErrorOptions, Feature
from fastapi_canon.integration import Integration
from fastapi_canon.logging import Logging


@dataclass(frozen=True, slots=True, init=False)
class CompositionConfig:
    features: tuple[Feature, ...]
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None
    integrations: tuple[Integration, ...]
    logging: Logging | None
    request_logging: bool
    overrides: tuple[Provider | Callable[[], Provider], ...]
    middleware: tuple[Middleware, ...]
    outer_middleware: tuple[Middleware, ...]


def background_plan(composition: CompositionConfig) -> BackgroundPlan:
    return BackgroundPlan(
        group for feature in composition.features for group in feature.background
    )


def logging_context(config: Logging | None) -> AbstractContextManager[None]:
    if config is None:
        return nullcontext()
    from fastapi_canon.composition.logging_runtime import configured_logging

    return configured_logging(config)
