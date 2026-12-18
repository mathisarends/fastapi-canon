from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from pydantic import JsonValue

from fastapi_canon import __version__
from fastapi_canon.cli.application import open_application
from fastapi_canon.integrations.sse.codegen.openapi import (
    ContractError,
    Document,
    export_schema,
)
from fastapi_canon.integrations.sse.codegen.writer import planned_files, write_files

if TYPE_CHECKING:
    from fastapi_canon.integrations.sse.codegen.diagnostics import GenerationDiagnostic


_CONFIG_KEYS = {"app", "schema", "clients"}
_CONFIG_TABLE = "tool.fastapi-canon.sse"
_CLIENT_KEYS = {
    "language",
    "output",
    "python-http-client",
    "strict",
    "allow-diagnostics",
    "diagnostics",
    "include-operations",
}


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
        f"[{_CONFIG_TABLE}]",
    )
    sync.add_argument(
        "--config",
        type=Path,
        default=Path("pyproject.toml"),
        help=f"TOML file with a [{_CONFIG_TABLE}] table (default: pyproject.toml)",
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
            from fastapi_canon.integrations.sse.codegen.diagnostics import (
                accepted_diagnostics,
                emit_diagnostics,
                write_diagnostics,
            )
            from fastapi_canon.integrations.sse.codegen.ir import build_ir
            from fastapi_canon.integrations.sse.codegen.python import generate_python
            from fastapi_canon.integrations.sse.codegen.typescript import (
                generate_typescript,
            )

            document = json.loads(args.schema.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise ContractError("The OpenAPI document must be an object")
            document = cast(Document, document)
            generation = _generation_metadata(
                document, args.language, args.python_http_client or "httpx"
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
    config = _load_config(config_path)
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


@dataclass(frozen=True, slots=True, kw_only=True)
class _ClientConfig:
    language: str
    output: str
    python_http_client: str | None
    include_operations: tuple[str, ...]
    strict: bool
    allow_diagnostics: str | None
    diagnostics: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _SyncConfig:
    schema: str
    app: str | None
    clients: tuple[_ClientConfig, ...]


def _load_config(path: Path) -> _SyncConfig:
    config = _config_table(path)
    if unknown := set(config) - _CONFIG_KEYS:
        raise ContractError(
            f"Unknown [{_CONFIG_TABLE}] keys: {', '.join(sorted(unknown))}"
        )
    schema, app = config.get("schema"), config.get("app")
    if not isinstance(schema, str):
        raise ContractError(f"[{_CONFIG_TABLE}] requires schema = '<path>'")
    if app is not None and not isinstance(app, str):
        raise ContractError(f"[{_CONFIG_TABLE}] app must be 'module:attribute'")
    tables = config.get("clients", [])
    if not isinstance(tables, list):
        raise ContractError(f"Use [[{_CONFIG_TABLE}.clients]] tables for clients")
    clients = tuple(
        _client_config(table, f"{_CONFIG_TABLE}.clients[{index}]")
        for index, table in enumerate(cast(list[object], tables))
    )
    if not clients and app is None:
        raise ContractError(f"[{_CONFIG_TABLE}] configures neither app nor clients")
    return _SyncConfig(schema=schema, app=app, clients=clients)


# smelt: ignore-next[typing/untyped-dict-return] -- raw TOML, parsed by callers
def _config_table(path: Path) -> Mapping[str, object]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ContractError(f"Invalid TOML in {path}: {exc}") from exc
    tool: object = document.get("tool", {})
    tables = cast(dict[str, object], tool) if isinstance(tool, dict) else {}
    raw_canon = tables.get("fastapi-canon", {})
    canon = cast(dict[str, object], raw_canon) if isinstance(raw_canon, dict) else {}
    config = canon.get("sse")
    if "fastapi-streams" in tables:
        print(
            "DeprecationWarning: [tool.fastapi-streams] is deprecated; "
            f"use [{_CONFIG_TABLE}] (legacy support lasts one transition release).",
            file=sys.stderr,
        )
        if "sse" not in canon:
            config = tables["fastapi-streams"]
    if not isinstance(config, dict):
        raise ContractError(f"{path} has no [{_CONFIG_TABLE}] table")
    return cast(dict[str, object], config)


def _client_config(table: object, where: str) -> _ClientConfig:
    if not isinstance(table, dict):
        raise ContractError(f"{where} must be a table")
    client = cast(dict[str, object], table)
    if unknown := set(client) - _CLIENT_KEYS:
        raise ContractError(f"Unknown {where} keys: {', '.join(sorted(unknown))}")
    language = client.get("language")
    if not isinstance(language, str) or language not in {"typescript", "python"}:
        raise ContractError(f"{where}.language must be 'typescript' or 'python'")
    output = _optional_string(client, "output", where)
    python_http_client = _optional_string(client, "python-http-client", where)
    allow_diagnostics = _optional_string(client, "allow-diagnostics", where)
    diagnostics = _optional_string(client, "diagnostics", where)
    if output is None:
        raise ContractError(f"{where} requires output = '<directory>'")
    include_operations = _included_operations(client, where)
    strict = client.get("strict", False)
    if not isinstance(strict, bool):
        raise ContractError(f"{where}.strict must be a boolean")
    return _ClientConfig(
        language=language,
        output=output,
        python_http_client=python_http_client,
        include_operations=include_operations,
        strict=strict,
        allow_diagnostics=allow_diagnostics,
        diagnostics=diagnostics,
    )


def _optional_string(client: Mapping[str, object], key: str, where: str) -> str | None:
    value = client.get(key)
    if value is not None and not isinstance(value, str):
        raise ContractError(f"{where}.{key} must be a string")
    return value


def _included_operations(client: Mapping[str, object], where: str) -> tuple[str, ...]:
    if "include-operations" not in client:
        return ()
    selections = client["include-operations"]
    items = cast(list[object], selections) if isinstance(selections, list) else []
    names = tuple(item for item in items if isinstance(item, str) and item)
    if not names or len(set(names)) != len(items):
        raise ContractError(f"{where}.include-operations requires unique nonempty IDs")
    return names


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


def _generation_metadata(
    document: Document, target: str, http_client: str
) -> dict[str, str | None]:
    encoded = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return {
        "generator": "fastapi-canon",
        "generator_version": __version__,
        "schema_sha256": hashlib.sha256(encoded).hexdigest(),
        "schema_hash_encoding": "canonical-json-v1",
        "target": target,
        "python_http_client": http_client if target == "python" else None,
    }


if __name__ == "__main__":
    sys.exit(main())
