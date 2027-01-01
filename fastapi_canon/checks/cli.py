from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi_canon.configuration import config_path
from fastapi_canon.errors import ConfigurationError

from .configuration import load_applications
from .options import THRESHOLDS, Threshold

_ROOT_CAUSES = 10
_ANALYSIS_ERRORS = (OSError, SyntaxError, UnicodeError, ValueError)

if TYPE_CHECKING:
    from .contracts import ContractReport


def main(arguments: Sequence[str] | None = None) -> int:
    prog = "fastapi-canon check errors"
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Check explicit application exceptions against HTTP, SSE, WebSocket, "
            "WebRTC and MCP raises declarations without importing application code."
        ),
        epilog="This is bounded source analysis, not proof of all runtime exception "
        "paths. "
        "Use --fail-on warning and --require-complete together to reject both "
        "contract gaps and incomplete analysis. "
        "Exit codes: 0 selected policy passes; 1 policy findings or stale "
        "reviewed entries; 2 invalid roots, configuration, source or arguments. "
        "With several --config files, the highest status of any application.",
    )
    parser.add_argument(
        "roots",
        nargs="*",
        type=Path,
        help="Python import roots, e.g. src (not src/app); not combined with --config",
    )
    parser.add_argument(
        "--reference-root",
        action="append",
        default=[],
        type=Path,
        dest="references",
        help=(
            "Import root whose definitions resolve without contributing operations, "
            "catalog entries or provider bindings. Adds to each application's "
            "configured reference roots. Repeatable."
        ),
    )
    parser.add_argument(
        "--external",
        action="append",
        default=[],
        metavar="PACKAGE",
        help=(
            "Top-level package that may be missing where the check runs, e.g. gi. "
            "Its calls resolve as library calls. Adds to each application's "
            "configured external packages. Repeatable."
        ),
    )
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        type=Path,
        dest="configs",
        help=(
            "fastapi-canon.toml or pyproject.toml with [checks.errors]; one "
            "application each, analyzed separately; repeatable"
        ),
    )
    parser.add_argument(
        "--fail-on",
        choices=THRESHOLDS,
        default="error",
        help=(
            "Use warning to exit 1 for CAN001/CAN002 missing mappings or declarations, "
            "note to exit 1 for CAN004 unused declarations as well (default: error)"
        ),
    )
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help=(
            "Exit 1 for CAN003 incomplete analysis or roots with neither supported "
            "operations nor a Worker; "
            "independent of --fail-on"
        ),
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format: text (default) or a JSON source-analysis report",
    )
    args = parser.parse_args(arguments)
    if args.configs and args.roots:
        return _fail(parser, args.format, "--config cannot be combined with roots")
    if not args.configs and not args.roots:
        default = config_path()
        if not default.is_file():
            return _fail(parser, args.format, "supply import roots or --config")
        args.configs = [default]
    if not args.configs:
        return _check_roots(parser, args)
    return _check_applications(parser, args)


def print_reports(reports: Sequence[tuple[str, Mapping[str, object]]]) -> None:
    applications = [{"name": name, "report": report} for name, report in reports]
    print(json.dumps({"schema_version": 1, "applications": applications}, indent=2))


def _check_roots(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    from .contracts import analyze_error_contracts  # noqa: PLC0415 -- keep shared reporting independent of error analysis

    try:
        report = analyze_error_contracts(
            args.roots, args.references, external=args.external
        )
    except _ANALYSIS_ERRORS as error:
        return _fail(parser, args.format, str(error))
    if args.format == "json":
        print_reports([(Path.cwd().name, report.as_dict())])
    else:
        _print(report)
    return _status(
        report,
        fail_on=args.fail_on,
        complete=args.require_complete,
    )


def _check_applications(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> int:
    from .contracts import analyze_error_contracts  # noqa: PLC0415 -- keep shared reporting independent of error analysis

    try:
        applications = load_applications(args.configs)
        for application in applications:
            if application.errors is None:
                raise ConfigurationError(f"{application.path}: missing [checks.errors]")
    except (OSError, ValueError) as error:
        return _fail(parser, args.format, str(error))
    status = 0
    results: list[tuple[str, Mapping[str, object]]] = []
    for application in applications:
        settings = application.errors
        assert settings is not None
        if args.format == "text" and len(applications) > 1:
            print(f"== {application.name} ({application.path})")
        try:
            report = analyze_error_contracts(
                list(settings.roots),
                (*settings.references, *args.references),
                reviewed=settings.reviewed,
                external=(*settings.external, *args.external),
            )
        except _ANALYSIS_ERRORS as error:
            status = 2
            results.append((application.name, {"error": str(error)}))
            if args.format == "text":
                print(f"{parser.prog}: {error}", file=sys.stderr)
            continue
        status = max(
            status,
            _status(
                report,
                fail_on=max(args.fail_on, settings.fail_on, key=THRESHOLDS.index),
                complete=args.require_complete or settings.require_complete,
            ),
        )
        results.append((application.name, report.as_dict()))
        if args.format == "text":
            _print(report)
    if args.format == "json":
        print_reports(results)
    return status


def _fail(parser: argparse.ArgumentParser, output: str, message: str) -> int:
    if output == "json":
        print_reports([(Path.cwd().name, {"error": message})])
        return 2
    return parser.exit(2, f"{parser.prog}: {message}\n")


def _status(report: ContractReport, *, fail_on: Threshold, complete: bool) -> int:
    return int(
        bool(
            (fail_on != "error" and report.gaps)
            or (fail_on == "note" and report.unused)
            or (complete and (report.incomplete or _empty(report)))
            or report.stale
        )
    )


def _print(report: ContractReport) -> None:
    for operation in report.operations:
        for diagnostic in operation.diagnostics:
            print(
                f"{diagnostic.path}:{diagnostic.line}: {diagnostic.code} "
                f"[{operation.function}] {diagnostic.message}"
            )
            if diagnostic.trace:
                print(f"  {' -> '.join(diagnostic.trace)}")
    causes = report.root_causes
    if causes:
        print("Root causes of incomplete analysis:")
    for cause in causes[:_ROOT_CAUSES]:
        print(
            f"  {cause.path}:{cause.line}: {cause.message} ({cause.operations} "
            "operations)"
        )
    if len(causes) > _ROOT_CAUSES:
        print(f"  ... and {len(causes) - _ROOT_CAUSES} more; use --format json")
    _print_reviews(report)
    print(
        f"Analyzed {len(report.operations)} operations; {report.gaps} contract "
        f"gaps; {report.incomplete} incomplete operations."
    )
    if report.worker_only:
        print("No Canon operations to check; the import roots declare a Worker.")
    elif not report.operations:
        print(
            "No supported Canon operations found; check the import roots and "
            "supported declaration forms."
        )


def _print_reviews(report: ContractReport) -> None:
    if report.reviewed:
        print("Accepted reviewed findings:")
    for review in report.reviewed:
        print(f"  {review.operation} {review.error} ({review.reason})")
    for review in report.unverified:
        subject = (
            f"{review.operation} is incomplete"
            if review.operation is not None
            else f"{report.incomplete} operations are incomplete"
        )
        print(
            f"Reviewed entry not checked, {subject}: "
            f"{review.error} through {review.through}"
        )
    for review in report.stale:
        print(
            "Stale reviewed entry matches no finding: "
            f"{review.operation or 'any operation'} {review.error} "
            f"through {review.through}"
        )


def _empty(report: ContractReport) -> bool:
    return not report.operations and not report.worker_only
