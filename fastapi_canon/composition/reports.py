from collections.abc import Iterable, Iterator
from itertools import chain

from fastapi import APIRouter, FastAPI

from fastapi_canon.diagnostics import CheckReport, CompositionInfo
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.routing.application_gate import declared_router

from .feature import Feature, declared_feature
from .installation import INSTALLATION_STATE_KEY, Installation, installed_description
from .installed import check_installation
from .introspection import describe_application


def check_app(app: FastAPI) -> CheckReport:
    return check_installation(app, _installation(app))


def inspect_app(app: FastAPI) -> CompositionInfo:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    return describe_application(app, installed_description(app))


def installed_components(app: FastAPI) -> tuple[Feature | APIRouter, ...]:
    features = _installation(app).features
    contributed = chain.from_iterable(feature.routers for feature in features)
    routers = nested_routers((app.router, *contributed))
    return (*map(declared_feature, features), *map(declared_router, routers))


def nested_routers(routers: Iterable[APIRouter]) -> Iterator[APIRouter]:
    for router in routers:
        yield router
        children = (getattr(route, "original_router", None) for route in router.routes)
        yield from nested_routers(
            child for child in children if isinstance(child, APIRouter)
        )


def _installation(app: FastAPI) -> Installation:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation):
        raise FeatureConfigurationError(
            "Build an Application into the app before checking it"
        )
    return installed
