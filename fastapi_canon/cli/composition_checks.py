from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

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
    Target,
    application_from,
    application_path,
    resolve_target,
    resolve_worker,
)

from .gates import ServedOperation, check_gates, served_operations, skipped_gates
from .requirements import check_components

if TYPE_CHECKING:
    from fastapi_canon.checks import GatePolicy


def check_targets(
    app: str | None,
    workers: Sequence[str],
    *,
    require_installed: Sequence[str],
    gates: GatePolicy | None,
    root: Path,
) -> CheckReport:
    with application_path(root):
        resolved = [resolve_worker(item, root=root) for item in workers]
        report = CheckReport((), ())
        installed = [worker.components for worker in resolved]
        served: list[tuple[ServedOperation, ...]] = []
        if app is not None:
            process = _check_target(app, root=root, inspect=gates is not None)
            report = process.report
            installed.append(process.components)
            served.append(process.operations)
        report = _with_workers(report, resolved)
        if report.has_errors:
            return report if gates is None else _joined(report, skipped_gates(report))
        reports = [report]
        if require_installed:
            reports.append(
                check_components(
                    chain.from_iterable(installed),
                    require_installed,
                    target=", ".join(filter(None, (app, *workers))),
                    root=root,
                )
            )
        if gates is not None:
            served.extend(_worker_operations(worker, root=root) for worker in resolved)
            reports.append(check_gates(served, gates))
    return _joined(*reports)


class _Process(NamedTuple):
    report: CheckReport
    components: tuple[Feature | APIRouter, ...] = ()
    operations: tuple[ServedOperation, ...] = ()


def _check_target(reference: str, *, root: Path, inspect: bool) -> _Process:
    target = resolve_target(reference, root=root)
    if isinstance(target.value, Worker):
        worker = target.value
        report = worker.check()
        operations = (
            _worker_operations(worker, root=root)
            if inspect and not report.has_errors
            else ()
        )
        return _Process(report, worker.components, operations)
    if isinstance(target.value, Application):
        report = target.value.check()
        if report.has_errors:
            return _Process(report)
    with application_from(
        target, reference, root=root, close_factory=close_installed_app
    ) as app:
        report = check_app(app)
        operations = (
            tuple(served_operations(app, root=root))
            if inspect and not report.has_errors
            else ()
        )
        return _Process(report, installed_components(app), operations)


def _worker_operations(worker: Worker, *, root: Path) -> tuple[ServedOperation, ...]:
    if not worker.routers:
        return ()
    owner = f"Worker {worker.name!r}"
    target = Target(worker.build(), created=True)
    with application_from(
        target, owner, root=root, close_factory=close_installed_app
    ) as app:
        return tuple(
            replace(item, label=f"{owner}: {item.label}")
            for item in served_operations(app, root=root)
        )


def _joined(*reports: CheckReport) -> CheckReport:
    return CheckReport(
        tuple(chain.from_iterable(report.issues for report in reports)),
        tuple(chain.from_iterable(report.checks for report in reports)),
    )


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
