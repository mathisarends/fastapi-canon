from collections.abc import Callable
from dataclasses import dataclass

from dishka import Provider
from fastapi import APIRouter
from starlette.middleware import Middleware

from fastapi_canon.composition.feature import ErrorOptions, Feature
from fastapi_canon.composition.workers import WorkerPlan
from fastapi_canon.integration import Integration


@dataclass(frozen=True, slots=True, init=False)
class CompositionConfig:
    features: tuple[Feature, ...]
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None
    integrations: tuple[Integration, ...]
    request_logging: bool
    overrides: tuple[Provider | Callable[[], Provider], ...]
    middleware: tuple[Middleware, ...]
    outer_middleware: tuple[Middleware, ...]


def worker_plan(composition: CompositionConfig) -> WorkerPlan:
    return WorkerPlan(
        group for feature in composition.features for group in feature.workers
    )
