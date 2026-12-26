import argparse
import io
import json
import subprocess
import sys
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from fastapi_canon.configuration import config_path
from fastapi_canon.errors import CanonError

from .config import load_config
from .generate import generate


def main(argv: Sequence[str] | None = None) -> int:  # noqa: C901, PLR0912 -- one branch per option
    parser = argparse.ArgumentParser(
        prog="fastapi-canon generate",
        description=(
            "Export contracts once and generate clients for the selected targets."
        ),
        epilog=(
            "Live sources import application code. The lifespan is never entered. "
            "--app overrides the project app, which overrides codegen.app. "
            "Without an app, saved contracts are read. "
            "Exit codes: 0 success, 1 drift, 2 invalid configuration or generator "
            "error. "
            "With several --config files, the highest status wins. "
            "Check/diff never writes Canon-owned files. External check commands "
            "must be read-only."
        ),
    )
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        type=Path,
        dest="configs",
        help="Version-2 configuration (default: fastapi-canon.toml, otherwise "
        "pyproject.toml); "
        "one service each, generated in its own process when repeated",
    )
    parser.add_argument(
        "--app",
        help="Use module:app or a synchronous app factory for one live configuration",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        help=(
            "Select a target; repeat for several targets (default: all targets); "
            "needs a single --config"
        ),
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Read saved contracts without importing application code",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check contracts and clients without writing",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Show contract and SDK differences (implies --check)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Text (default) summary or versioned JSON report",
    )
    args = parser.parse_args(argv)
    if args.app is not None and (len(args.configs) > 1 or args.offline):
        return _fail(
            args,
            "--app needs a single config and live generation",
            offline=args.offline,
        )
    if len(args.configs) > 1:
        return _generate_each(args)
    captured = io.StringIO()
    offline = args.offline
    try:
        with redirect_stdout(captured), redirect_stderr(captured):
            path = args.configs[0] if args.configs else config_path()
            config = load_config(path)
            if args.app is not None:
                config = replace(config, app=args.app)
            offline = offline or config.app is None
            results = generate(
                config,
                targets=tuple(args.target),
                offline=offline,
                check=args.check,
                diff=args.diff,
            )
    except Exception as error:  # noqa: BLE001 -- exports and generator plugins may fail; keep the CLI error envelope
        match error:
            case ImportError():
                message = "Install fastapi-canon[codegen] to generate SDKs"
            case CanonError() | ValueError() | TypeError() | OSError():
                message = str(error)
            case _:
                message = (
                    f"Generation failed ({type(error).__name__}); check configuration "
                    "and application export"
                )
        return _fail(args, message, offline=offline, diagnostics=captured.getvalue())
    code = (
        2
        if any(item.status == "error" for item in results)
        else int(any(item.status in {"drift", "blocked"} for item in results))
    )
    if args.format == "json":
        if code == 2:
            status = "error"
        elif code == 1:
            status = "drift"
        else:
            status = "success"
        print(
            json.dumps(
                {
                    "schema_version": 2,
                    "status": status,
                    "check": args.check or args.diff,
                    "offline": offline,
                    "steps": [asdict(item) for item in results],
                    "diagnostics": captured.getvalue(),
                },
                indent=2,
            )
        )
    else:
        if captured.getvalue():
            print(captured.getvalue(), end="", file=sys.stderr)
        for item in results:
            print(f"{item.name}: {item.status}")
            for changed in item.changes:
                print(f"  {changed}")
            if item.diff:
                print(item.diff, end="")
            if item.output:
                print(item.output, end="" if item.output.endswith("\n") else "\n")
    return code


def _generate_each(args: argparse.Namespace) -> int:
    if args.target:
        return _fail(args, "--target needs a single --config", offline=args.offline)
    flags = [
        flag
        for flag, enabled in (
            ("--offline", args.offline),
            ("--check", args.check),
            ("--diff", args.diff),
        )
        if enabled
    ]
    status = 0
    reports: list[dict[str, Any]] = []
    for path in args.configs:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "fastapi_canon",
                "generate",
                "--config",
                str(path),
                "--format",
                args.format,
                *flags,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        status = max(status, result.returncode if result.returncode in (0, 1) else 2)
        print(result.stderr, file=sys.stderr, end="")
        if args.format == "text":
            print(f"== {path.as_posix()}")
            print(result.stdout, end="")
            continue
        try:
            report = json.loads(result.stdout)
        except ValueError:
            status = 2
            report = {"status": "error", "error": "missing JSON report"}
        report.pop("schema_version", None)
        reports.append({"config": path.as_posix(), "report": report})
    if args.format == "json":
        print(json.dumps({"schema_version": 2, "configurations": reports}, indent=2))
    return status


def _fail(
    args: argparse.Namespace, message: str, *, offline: bool, diagnostics: str = ""
) -> int:
    if args.format == "json":
        print(
            json.dumps(
                {
                    "schema_version": 2,
                    "status": "error",
                    "error": message,
                    "check": args.check or args.diff,
                    "offline": offline,
                    "diagnostics": diagnostics,
                    "steps": [],
                }
            )
        )
    else:
        print(f"fastapi-canon generate: {message}", file=sys.stderr)
    return 2
