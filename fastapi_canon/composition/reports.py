from dataclasses import replace
from typing import Literal

from fastapi import FastAPI

from fastapi_canon.diagnostics import CheckReport, CheckResult, CompositionInfo
from fastapi_canon.errors import FeatureConfigurationError

from .checks import prepare_composition
from .configuration import CompositionConfig, as_worker
from .installation import INSTALLATION_STATE_KEY, Installation, installed_description
from .installed import check_installation
from .introspection import describe_application


def check_app(app: FastAPI) -> CheckReport:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation):
        raise FeatureConfigurationError(
            "Build a Composition into the app before checking it"
        )
    report = check_installation(app, installed)
    if installed.composition is None:
        return report
    return with_workers(report, installed.composition)


def inspect_app(app: FastAPI) -> CompositionInfo:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    return describe_application(app, installed_description(app))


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


def _status(report: CheckReport) -> Literal["passed", "failed", "incomplete"]:
    if report.has_errors:
        return "failed"
    return "passed" if report.complete else "incomplete"
