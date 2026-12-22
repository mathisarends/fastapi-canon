from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from pydantic import JsonValue

from fastapi_canon.cli.application import open_application

from .config import CONFIG_TABLE, load_config
from .openapi import (
    ContractError,
    Document,
    export_schema,
)
from .writer import GenerationMetadata, planned_files, write_files

if TYPE_CHECKING:
    from .diagnostics import GenerationDiagnostic


def main(argv: list[str] | None = None) -> int:
    # smelt: ignore-next[layout/forbidden-docstring] -- the command list shows it
    """Export SSE contracts and generate Python or TypeScript clients."""
    parser = argparse.ArgumentParser(prog="fastapi-canon sse")
    commands = parser.add_subparsers(dest="command", required=True)
    schema = commands.add_parser("schema", help="Export and validate OpenAPI 3.2")
    schema.add_argument("--app", required=True)
    schema.add_argument("--output", required=True, type=Path)
    schema.add_argument("--check", action="store_true")
    _add_diff(schema)
    for name in ("generate", "check"):
        command = commands.add_parser(
            name,
            help="Generate a client"
            if name == "generate"
            else "Check schema and generated-client drift",
        )
        command.add_argument("--schema", required=True, type=Path)
        command.add_argument(
            "--language", choices=["typescript", "python"], default="typescript"
        )
        command.add_argument("--output", required=True, type=Path)
        command.add_argument(
            "--include-operation",
            action="append",
            dest="include_operations",
            help="Select an SSE operation ID; repeat for multiple operations",
        )
        command.add_argument("--diagnostics", type=Path, help="Write JSON diagnostics")
        command.add_argument(
            "--strict", action="store_true", help="Fail on unaccepted diagnostics"
        )
        command.add_argument(
            "--allow-diagnostics",
            type=Path,
            help="JSON allowances with exact IDs and review reasons",
        )
        command.add_argument(
            "--python-http-client",
            choices=["httpx", "httpx2"],
            help="Python HTTP library (default: httpx; opt in with httpx2)",
        )
        if name == "generate":
            command.add_argument("--check", action="store_true")
        else:
            command.set_defaults(check=True)
            command.add_argument(
                "--app", help="Also compare the app's contract with --schema"
            )
        _add_diff(command)
    sync = commands.add_parser(
        "sync",
        help="Export the schema and generate every client configured in "
        f"[{CONFIG_TABLE}]",
    )
    sync.add_argument(
        "--config",
        type=Path,
        default=Path("pyproject.toml"),
        help=f"TOML file with a [{CONFIG_TABLE}] table (default: pyproject.toml)",
    )
    sync.add_argument("--check", action="store_true")
    _add_diff(sync)
    args = parser.parse_args(argv)
    try:
        if args.diff and not args.check:
            raise ContractError("--diff requires --check")
        if args.command == "sync":
            return _sync(args.config, check=args.check, diff=args.diff)
        if args.command == "schema":
            return _export_schema_file(
                args.app,
                cast(Path, args.output),
                root=Path.cwd(),
                check=args.check,
                diff=args.diff,
            )
        else:
            if args.diagnostics:
                report = args.diagnostics.resolve()
                output = args.output.resolve()
                inputs = {args.schema.resolve()}
                if args.allow_diagnostics:
                    inputs.add(args.allow_diagnostics.resolve())
                if report in inputs or report == output or output in report.parents:
                    raise ContractError(
                        "--diagnostics must be outside the generated output "
                        "and input files"
                    )
            if args.language != "python" and args.python_http_client is not None:
                raise ContractError("--python-http-client requires --language python")
            from .diagnostics import (
                accepted_diagnostics,
                emit_diagnostics,
                write_diagnostics,
            )
            from .ir import build_ir
            from .python import generate_python
            from .typescript import (
                generate_typescript,
            )

            document = json.loads(args.schema.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise ContractError("The OpenAPI document must be an object")
            document = cast(Document, document)
            generation = GenerationMetadata.of(
                document,
                target=args.language,
                http_client=args.python_http_client or "httpx",
            )
            if args.command == "check" and args.app:
                expected = _app_schema(args.app, root=Path.cwd())
                if expected != document:
                    print(
                        f"Out of date: {args.schema} (application contract changed)",
                        file=sys.stderr,
                    )
                    if args.diff:
                        _print_diff(
                            args.schema,
                            _schema_text_of(document),
                            _schema_text_of(expected),
                        )
                    return 1
            diagnostics: list[GenerationDiagnostic] = []
            contract = build_ir(
                document,
                target=args.language,
                diagnostics=diagnostics,
                include_operations=tuple(args.include_operations)
                if args.include_operations is not None
                else None,
            )
            if args.diagnostics:
                write_diagnostics(
                    args.diagnostics,
                    diagnostics,
                    set(),
                    generation=generation,
                )
            accepted: set[str] = (
                accepted_diagnostics(
                    diagnostics, json.loads(args.allow_diagnostics.read_text("utf-8"))
                )
                if args.allow_diagnostics
                else set()
            )
            if args.diagnostics:
                write_diagnostics(
                    args.diagnostics,
                    diagnostics,
                    accepted,
                    generation=generation,
                )
            pending = [item for item in diagnostics if item.id not in accepted]
            emit_diagnostics(pending)
            if args.strict and pending:
                raise ContractError(
                    f"{len(pending)} unaccepted generation diagnostics; "
                    "review --diagnostics and provide explicit --allow-diagnostics"
                )
            generated = (
                generate_python(
                    contract, http_client=args.python_http_client or "httpx"
                )
                if args.language == "python"
                else generate_typescript(contract)
            )
            changed = write_files(
                args.output, generated, check=args.check, generation=generation
            )
            if args.check and changed:
                for path in changed:
                    print(f"Out of date: {path}", file=sys.stderr)
                if args.diff:
                    planned = planned_files(generated, generation=generation)
                    root = args.output.resolve()
                    for path in changed:
                        name = path.relative_to(root).as_posix()
                        _print_diff(
                            args.output / name,
                            _read(path),
                            planned.get(name),
                        )
                return 1
    except (
        ContractError,
        OSError,
        TypeError,
        ValueError,
        ImportError,
        AttributeError,
    ) as exc:
        message = str(exc)
        if isinstance(exc, ImportError) and exc.name in {"jinja2", "jsonschema"}:
            message = "Install fastapi-canon[codegen] to generate clients"
        print(f"fastapi-canon sse: {message}", file=sys.stderr)
        return 2
    return 0


def _add_diff(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--diff",
        action="store_true",
        help="With --check, print a unified diff of out-of-date files to stdout",
    )


def _sync(config_path: Path, *, check: bool, diff: bool) -> int:
    config = load_config(config_path)
    root = config_path.resolve().parent
    schema = root / config.schema
    status = 0
    if config.app is not None:
        status = _export_schema_file(
            config.app, schema, root=root, check=check, diff=diff
        )
        if status == 1 and not schema.is_file():
            return status
    flags = [*(["--check"] if check else []), *(["--diff"] if diff else [])]
    for client in config.clients:
        step = [
            "generate",
            "--schema",
            str(schema),
            "--language",
            client.language,
            "--output",
            str(root / client.output),
        ]
        if client.python_http_client is not None:
            step += ["--python-http-client", client.python_http_client]
        for operation in client.include_operations:
            step += ["--include-operation", operation]
        if client.strict:
            step.append("--strict")
        if client.allow_diagnostics is not None:
            step += ["--allow-diagnostics", str(root / client.allow_diagnostics)]
        if client.diagnostics is not None:
            step += ["--diagnostics", str(root / client.diagnostics)]
        status = max(status, main(step + flags))
        if status == 2:
            break
    return status


def _export_schema_file(
    reference: str,
    output: Path,
    *,
    root: Path,
    check: bool,
    diff: bool,
) -> int:
    content = _schema_text_of(_app_schema(reference, root=root))
    if check:
        if output.is_file() and output.read_bytes() == content.encode("utf-8"):
            return 0
        print(f"Out of date: {output}", file=sys.stderr)
        if diff:
            _print_diff(output, _read(output), content)
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8", newline="\n")
    return 0


def _app_schema(reference: str, *, root: Path) -> dict[str, JsonValue]:
    with open_application(reference, root=root) as app:
        return export_schema(app)


def _schema_text_of(document: Mapping[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _read(path: Path) -> str | None:
    if not path.is_file():
        return None
    return path.read_bytes().decode("utf-8", errors="replace")


def _print_diff(path: Path, before: str | None, after: str | None) -> None:
    name = path.as_posix()
    lines = difflib.unified_diff(
        (before or "").splitlines(keepends=True),
        (after or "").splitlines(keepends=True),
        "/dev/null" if before is None else f"a/{name}",
        "/dev/null" if after is None else f"b/{name}",
    )
    for line in lines:
        sys.stdout.write(line if line.endswith("\n") else line + "\n")


if __name__ == "__main__":
    sys.exit(main())
