import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from contextlib import nullcontext, redirect_stdout
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from fastapi_canon.checks import ApplicationConfig, load_applications
from fastapi_canon.checks.cli import print_reports
from fastapi_canon.composition import Composition, inspect_app
from fastapi_canon.configuration import config_path
from fastapi_canon.diagnostics import (
    CheckReport,
    CompositionInfo,
    ErrorInfo,
    FeatureInfo,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import load_reference

from .application import application_target, installed_application
from .requirements import check_application


def main(arguments: Sequence[str], *, inspect: bool = False) -> int:
    command = "inspect" if inspect else "check composition"
    description = (
        (
            "Describe the installed composition of an application or synchronous app "
            "factory."
        )
        if inspect
        else "Check a Composition or the application selected by --app."
    )
    app_help = (
        "module:app or module:factory; dotted attributes are supported"
        if inspect
        else (
            "Check module:app or a synchronous factory called without arguments. With "
            "--composition only, the default is a fresh FastAPI app."
        )
    )
    parser = argparse.ArgumentParser(
        prog=f"fastapi-canon {command}",
        description=description,
        epilog=(
            (
                "Imports and synchronous app factories execute application code. The "
                "lifespan is never entered. "
            )
            + (
                "Exit codes: 0 success; 2 invalid target or unavailable snapshot."
                if inspect
                else "Exit codes: 0 success; 1 findings at the selected threshold or "
                "incomplete report when required; 2 invalid target. "
                "Passing these checks is not proof of runtime exception coverage."
            )
        ),
    )
    parser.add_argument("--app", help=app_help)
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format: text (default) or a JSON snapshot/check report",
    )
    if inspect:
        parser.add_argument(
            "--config",
            type=Path,
            action="append",
            help=(
                "Read the project app or fall back to codegen.app in "
                "fastapi-canon.toml or pyproject.toml"
            ),
        )
    else:
        parser.add_argument(
            "--composition",
            help=(
                "module:composition resolving to a Composition instance; dotted "
                "attributes are supported"
            ),
        )
        parser.add_argument(
            "--require-complete",
            action="store_true",
            help=(
                "Exit 1 if a check is skipped or incomplete; does not execute "
                "unmodeled runtime behavior"
            ),
        )
        parser.add_argument(
            "--fail-on",
            choices=("error", "warning"),
            default="error",
            help=(
                "Finding threshold for exit 1: error (default), or warning to include "
                "warnings"
            ),
        )
        parser.add_argument(
            "--config",
            action="append",
            default=[],
            type=Path,
            dest="configs",
            help="Use fastapi-canon.toml or pyproject.toml. Read "
            "checks.composition.app, then the project app, then codegen.app. "
            "Repeat for separate processes. --app overrides a single config.",
        )
    parser.set_defaults(require_installed=())
    args = parser.parse_args(arguments)
    if inspect:
        try:
            args.app, root = application_target(args.app, args.config)
        except (OSError, ValueError) as error:
            return _fail(args.format, str(error), inspect=True)
        return _run(args, inspect=True, root=root)
    if not args.configs and args.composition is None:
        default = config_path()
        if args.app is None or default.is_file():
            args.configs = [default]
    if args.configs:
        if args.composition is not None:
            return _fail(args.format, "--config cannot be combined with --composition")
        return _check_configured(args)
    return _run(args, inspect=inspect, root=Path.cwd())


def _check_configured(args: argparse.Namespace) -> int:
    try:
        applications = load_applications(args.configs, app=args.app)
        for item in applications:
            if item.composition is None:
                raise ConfigurationError(
                    f"{item.path}: set app or pass --app module:app"
                )
    except (OSError, ValueError) as error:
        return _fail(args.format, str(error))
    if len(applications) == 1:
        (application,) = applications
        settings = application.composition
        assert settings is not None
        args.app = settings.app
        args.require_complete = args.require_complete or settings.require_complete
        args.require_installed = settings.require_installed
        if settings.fail_on_warning:
            args.fail_on = "warning"
        return _run(
            args, inspect=False, root=application.path.parent, name=application.name
        )
    return _check_separately(args, applications)


def _check_separately(
    args: argparse.Namespace, applications: Sequence[ApplicationConfig]
) -> int:
    status = 0
    reports: list[tuple[str, dict[str, Any]]] = []
    for application in applications:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "fastapi_canon",
                "check",
                "composition",
                "--config",
                str(application.path),
                "--format",
                args.format,
                "--fail-on",
                args.fail_on,
                *(["--require-complete"] if args.require_complete else []),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        status = max(status, result.returncode if result.returncode in (0, 1) else 2)
        print(result.stderr, file=sys.stderr, end="")
        if args.format == "text":
            print(f"== {application.name} ({application.path})")
            print(result.stdout, end="")
            continue
        try:
            (entry,) = json.loads(result.stdout)["applications"]
            report = entry["report"]
            if not isinstance(report, dict):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            status = 2
            report = {"error": "missing JSON report"}
        reports.append((application.name, report))
    if args.format == "json":
        print_reports(reports)
    return status


def _run(
    args: argparse.Namespace, *, inspect: bool, root: Path, name: str | None = None
) -> int:
    application = name if name is not None else Path.cwd().name
    try:
        result = _load_report(args, inspect=inspect, root=root)
        _print_report(application, result, as_json=args.format == "json")
    except (ImportError, AttributeError, ValueError, TypeError) as error:
        return _fail(args.format, str(error), inspect=inspect, name=application)
    if isinstance(result, CheckReport):
        if args.require_complete and not result.complete:
            return 1
        return int(
            result.has_errors or (args.fail_on == "warning" and bool(result.issues))
        )
    return 0


def _load_report(
    args: argparse.Namespace, *, inspect: bool, root: Path
) -> CompositionInfo | CheckReport:
    try:
        with redirect_stdout(sys.stderr) if args.format == "json" else nullcontext():
            return _analyze(args, inspect=inspect, root=root)
    except (ImportError, AttributeError, ValueError, TypeError):
        raise
    except (Exception, SystemExit) as error:
        target = args.app or args.composition
        raise ConfigurationError(
            f"Cannot analyze {target!r} ({type(error).__name__})"
        ) from error


def _print_report(
    application: str, result: CompositionInfo | CheckReport, *, as_json: bool
) -> None:
    try:
        if not as_json:
            _print_text(result)
            return
        payload = asdict(result)
        if isinstance(result, CheckReport):
            payload.update(has_errors=result.has_errors, complete=result.complete)
            print_reports([(application, payload)])
        else:
            print(json.dumps({"schema_version": 3, **payload}, indent=2))
    except (Exception, SystemExit) as error:
        raise ConfigurationError(
            f"Cannot serialize the application report ({type(error).__name__})"
        ) from error


def _print_text(result: CompositionInfo | CheckReport) -> None:
    if isinstance(result, CompositionInfo):
        _print_composition(result)
    else:
        _print_issues(result)


def _print_composition(result: CompositionInfo) -> None:
    for feature in result.features:
        _print_feature(feature)
    for websocket in result.websockets:
        print(f"WebSocket {websocket.kind} {websocket.path}")
        for method in websocket.methods:
            print(f"  method: {method}")
        for stream in websocket.streams:
            print(f"  stream: {stream}")
        for method in websocket.methods_added_late:
            print(f"  not served, declared too late: {method}")
    for endpoint in result.mcp_endpoints:
        state = "authenticated" if endpoint.authenticated else "no authentication"
        print(f"MCP endpoint {endpoint.path} ({state})")


def _print_feature(feature: FeatureInfo) -> None:
    print(f"Feature {feature.name}")
    for provider in feature.providers:
        print(f"  provider source: {provider}")
    for port in feature.uninstrumented_ports or ():
        print(f"  port without instrumentation: {port}")
    for operation in (*feature.operations, *feature.websocket_operations):
        print(
            f"  {'|'.join(operation.methods)} {operation.path} "
            f"[{operation.operation_id}]"
        )
        print(f"    gates: {', '.join(operation.gates) or 'none'}")
        for dependency in operation.dependencies:
            print(f"    dependency: {dependency.name} ({dependency.origin})")
        _print_errors(operation.errors)
    for declared in feature.mcp_operations:
        print(f"  MCP {declared.kind} {declared.name}")
        print(f"    gates: {', '.join(declared.gates) or 'none'}")
        _print_errors(declared.errors)


def _print_issues(result: CheckReport) -> None:
    for issue in result.issues:
        print(f"{issue.code}: {issue.message}")
        if issue.feature_names:
            print(f"  Features: {', '.join(issue.feature_names)}")
        for location in issue.locations:
            print(f"  {location}")
        print(f"  Hint: {issue.hint}")
    for check in result.checks:
        reason = "" if check.reason is None else f" ({check.reason})"
        print(f"{check.name}: {check.status}{reason}")


def _analyze(
    args: argparse.Namespace, *, inspect: bool, root: Path
) -> CompositionInfo | CheckReport:
    if inspect:
        with installed_application(args.app, root=root) as app:
            return inspect_app(app)
    elif args.composition is not None or args.app:
        target = None
        if args.composition is not None:
            target = load_reference(args.composition, root=root)
            if not isinstance(target, Composition):
                raise ConfigurationError("check target must be a Composition")
        application = (
            installed_application(args.app, root=root)
            if args.app
            else nullcontext(FastAPI())
        )
        with application as app:
            return (
                target.check(app)
                if target is not None
                else check_application(
                    app, args.require_installed, target=args.app, root=root
                )
            )
    else:
        raise ConfigurationError(
            "Supply --composition module:composition or --app module:app"
        )


def _print_errors(errors: Sequence[ErrorInfo]) -> None:
    for error in errors:
        print(f"    error: {error.code} {error.status} ({error.origin})")


def _fail(
    output: str, message: str, *, inspect: bool = False, name: str | None = None
) -> int:
    if output != "json":
        print(message, file=sys.stderr)
    elif inspect:
        print(json.dumps({"schema_version": 3, "error": message}))
    else:
        print_reports(
            [(name if name is not None else Path.cwd().name, {"error": message})]
        )
    return 2
