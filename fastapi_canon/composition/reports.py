from collections.abc import Iterable, Iterator
from dataclasses import replace
from itertools import chain
from typing import Literal

from fastapi import APIRouter, FastAPI

from fastapi_canon.diagnostics import CheckReport, CheckResult, CompositionInfo
from fastapi_canon.errors import FeatureConfigurationError

from .checks import prepare_composition
from .configuration import CompositionConfig, as_worker
from .feature import Feature
from .installation import INSTALLATION_STATE_KEY, Installation, installed_description
from .installed import check_installation
from .introspection import describe_application


def check_app(app: FastAPI) -> CheckReport:
    installed = _installation(app)
    report = check_installation(app, installed)
    if installed.composition is None:
        return report
    return with_workers(report, installed.composition)


def inspect_app(app: FastAPI) -> CompositionInfo:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    return describe_application(app, installed_description(app))


def installed_components(app: FastAPI) -> tuple[Feature | APIRouter, ...]:
    features = _installation(app).features
    contributed = chain.from_iterable(feature.routers for feature in features)
    return (*features, *_nested_routers((app.router, *contributed)))


def with_workers(report: CheckReport, composition: CompositionConfig) -> CheckReport:
    if composition.declared is not None:
        return report
    issues = list(report.issues)
    checks = list(report.checks)
    known = {(issue.code, issue.message) for issue in issues}
    for worker in composition.workers:
        derived = as_worker(composition, worker)
        own = prepare_composition(worker.application(), derived).report
        issues.extend(
            replace(issue, message=f"Worker {worker.name!r}: {issue.message}")
            for issue in own.issues
            if (issue.code, issue.message) not in known
        )
        checks.append(CheckResult(f"workers.{worker.name}", _status(own)))
    return CheckReport(tuple(issues), tuple(checks))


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


def _nested_routers(routers: Iterable[APIRouter]) -> Iterator[APIRouter]:
    for router in routers:
        yield router
        children = (getattr(route, "original_router", None) for route in router.routes)
        yield from _nested_routers(
            child for child in children if isinstance(child, APIRouter)
        )


def _status(report: CheckReport) -> Literal["passed", "failed", "incomplete"]:
    if report.has_errors:
        return "failed"
    return "passed" if report.complete else "incomplete"
