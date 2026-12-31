import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import NamedTuple

from fastapi_canon.checks import ApplicationConfig, load_applications
from fastapi_canon.checks.cli import print_reports
from fastapi_canon.checks.options import THRESHOLDS
from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.rules import RULES
from fastapi_canon.checks.structure import Report, analyze_structure
from fastapi_canon.configuration import config_path
from fastapi_canon.errors import ConfigurationError


class _Target(NamedTuple):
    name: str
    root: Path
    policy: Policy


def rules(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon rules",
        description="List opt-in structure rules and default severities.",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(arguments)
    if args.format == "json":
        entries = [asdict(rule) for rule in RULES.values()]
        print(json.dumps({"schema_version": 1, "rules": entries}, indent=2))
    else:
        for rule in RULES.values():
            print(f"{rule.code} [{rule.severity}] {rule.repair}")
    return 0


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon check structure",
        description=(
            "Check opt-in Python conventions without importing application code. "
            "All rules are off by default."
        ),
        epilog=(
            "Exit codes: 0 policy passes, 1 findings, stale ignores "
            "or required coverage, 2 invalid configuration, source or arguments."
        ),
    )
    parser.add_argument(
        "roots",
        nargs="*",
        type=Path,
        help="Python import roots instead of a configuration",
    )
    parser.add_argument(
        "--config",
        type=Path,
        action="append",
        help="Read [checks.structure] from a project file. Repeatable.",
    )
    parser.add_argument(
        "--select",
        action="append",
        default=[],
        help="Replace the configured selection with groups, rules or ALL. Repeatable.",
    )
    parser.add_argument(
        "--ignore",
        action="append",
        default=[],
        help="Exclude additional groups or rules from the selection. Repeatable.",
    )
    parser.add_argument(
        "--fail-on",
        choices=THRESHOLDS,
        help="Minimum severity for exit 1 (default: error)",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="Fail on an empty scan or unresolved registration list",
    )
    args = parser.parse_args(arguments)
    try:
        return _check(args)
    except (OSError, ValueError, SyntaxError, ImportError) as error:
        if args.format == "json":
            print_reports([(Path.cwd().name, {"error": str(error)})])
        else:
            print(f"{parser.prog}: {error}", file=sys.stderr)
        return 2


def _check(args: argparse.Namespace) -> int:
    targets = _targets(args)
    results = []
    status = 0
    selected = _selectors(args.select)
    ignored = _selectors(args.ignore)
    for name, root, policy in targets:
        levels = policy.enabled(selected, ignored=ignored)
        report = analyze_structure(policy, levels, root)
        status = max(
            status,
            report.status(
                args.fail_on or policy.fail_on,
                complete=args.require_complete or policy.require_complete,
            ),
        )
        if args.format == "json":
            results.append((name, asdict(report)))
        else:
            if len(targets) > 1:
                print(f"== {name} ({root})")
            _print(report, len(levels))
    if args.format == "json":
        print_reports(results)
    return status


def _selectors(values: Sequence[str]) -> list[str]:
    selectors: list[str] = []
    for value in values:
        selectors.extend(item.strip() for item in value.split(","))
    return selectors


def _targets(args: argparse.Namespace) -> list[_Target]:
    if args.roots:
        if args.config:
            raise ConfigurationError("--config cannot be combined with roots")
        roots = tuple(path.resolve() for path in args.roots)
        return [_Target(Path.cwd().name, Path.cwd(), Policy(roots))]
    applications = load_applications(args.config or [config_path()])
    return [_Target(app.name, app.path.parent, _policy(app)) for app in applications]


def _policy(app: ApplicationConfig) -> Policy:
    if app.structure is None:
        raise ConfigurationError(
            f"{app.path}: missing [checks.structure]. Supply import roots."
        )
    return app.structure


def _print(report: Report, count: int) -> None:
    if not count:
        print("No structure rules enabled. Use --select GROUP/RULE or --select ALL.")
        return
    for finding in (*report.diagnostics, *report.incomplete):
        print(
            f"{finding.path}:{finding.line}: {finding.code} "
            f"[{finding.severity}] {finding.message}"
        )
    for reason in report.stale:
        print(f"Unused structure ignore: {reason}")
    print(
        f"Checked {report.modules} modules with {count} rules. "
        f"{len(report.diagnostics)} findings, {len(report.incomplete)} incomplete."
    )
