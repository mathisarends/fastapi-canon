from collections.abc import Sequence
from dataclasses import replace
from itertools import chain
from pathlib import Path
from typing import Literal

from fastapi import APIRouter

from fastapi_canon.composition import (
    Application,
    Feature,
    Worker,
    check_app,
    installed_components,
)
from fastapi_canon.composition.installation import close_installed_app
from fastapi_canon.diagnostics import CheckReport, CheckResult
from fastapi_canon.targets import (
    application_from,
    application_path,
    resolve_target,
    resolve_worker,
)

from .requirements import check_components

type _Components = tuple[Feature | APIRouter, ...]


def check_targets(
    app: str | None,
    workers: Sequence[str],
    *,
    require_installed: Sequence[str],
    root: Path,
) -> CheckReport:
    with application_path(root):
        resolved = [resolve_worker(item, root=root) for item in workers]
        report = CheckReport((), ())
        installed = [worker.components for worker in resolved]
        if app is not None:
            report, components = _check_target(app, root=root)
            installed.append(components)
        report = _with_workers(report, resolved)
        if report.has_errors or not require_installed:
            return report
        required = check_components(
            chain.from_iterable(installed),
            require_installed,
            target=", ".join(filter(None, (app, *workers))),
            root=root,
        )
    return CheckReport(
        (*report.issues, *required.issues), (*report.checks, *required.checks)
    )


def _check_target(reference: str, *, root: Path) -> tuple[CheckReport, _Components]:
    target = resolve_target(reference, root=root)
    if isinstance(target.value, Worker):
        return target.value.check(), target.value.components
    if isinstance(target.value, Application):
        report = target.value.check()
        if report.has_errors:
            return report, ()
    with application_from(
        target, reference, root=root, close_factory=close_installed_app
    ) as app:
        return check_app(app), installed_components(app)


def _with_workers(report: CheckReport, workers: Sequence[Worker]) -> CheckReport:
    issues = list(report.issues)
    checks = list(report.checks)
    known = {(issue.code, issue.message) for issue in issues}
    for worker in workers:
        own = worker.check()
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
