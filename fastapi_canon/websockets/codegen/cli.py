from __future__ import annotations

import argparse
import ast
import json
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from fastapi_canon.codegen import write_generated_files
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets.schema import (
    ProtocolReferenceError,
    load_contract_source,
    render_contract,
)

from . import (
    render_python_client,
    render_typescript_client,
)
from .arguments import argument_parser
from .bindings import load_binding
from .config import config_arguments, config_contract
from .ir import UnsupportedSchemaError
from .options import (
    PythonClientOptions,
    TypeScriptClientOptions,
)
from .writer import write_files


def main(argv: Sequence[str] | None = None) -> int:
    # smelt: ignore-next[layout/forbidden-docstring] -- the command list shows it
    """Export OpenRPC contracts and generate WebSocket clients."""
    parser = argument_parser()
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "schema":
            return _schema(arguments)
        return _generate(arguments)
    except (OSError, ValueError, ProtocolReferenceError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except ModuleNotFoundError as error:
        if error.name != "jinja2":
            raise
        print(f"error: {error}", file=sys.stderr)
        return 2


def _schema(arguments: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path.cwd()))
    try:
        source = load_contract_source(arguments.source)
        contract = render_contract(
            source,
            title=arguments.title,
            description=arguments.description,
            servers=(
                tuple(_server(entry) for entry in arguments.server)
                if arguments.server
                else None
            ),
        )
    finally:
        sys.path.pop(0)
    output = arguments.output
    changed = write_generated_files(
        output.parent, {output.name: contract}, check=arguments.check
    )
    if arguments.check:
        return _report_check(changed, subject="Contract")
    for path in changed:
        print(f"Wrote {path}")
    if not changed:
        print("Contract is up to date")
    return 0


def _generate(arguments: argparse.Namespace) -> int:
    if arguments.config is not None:
        return _generate_config(arguments.config, check=arguments.check)
    if (
        arguments.schema is None
        or arguments.language is None
        or arguments.output is None
    ):
        print(
            "error: schema, --language, and --output are required without --config",
            file=sys.stderr,
        )
        return 2
    return _generate_one(arguments)


def _generate_one(arguments: argparse.Namespace) -> int:
    document = json.loads(arguments.schema.read_text(encoding="utf-8"))
    try:
        files = _render_client(arguments, document)
    except (UnsupportedSchemaError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    changed = write_files(arguments.output, files, check=arguments.check)
    return _report_generation(changed, check=arguments.check)


def _generate_config(path: Path, *, check: bool) -> int:
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
        if config.get("version") != 1:
            raise ConfigurationError("version must be 1")
        clients = config["clients"]
        if not isinstance(clients, list) or not clients:
            raise ConfigurationError("clients must be a non-empty array of tables")
    except (OSError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError) as error:
        print(f"error: Invalid client config {path}: {error}", file=sys.stderr)
        return 2

    try:
        contract = config.get("contract")
        contract_job = (
            config_contract(path.parent, contract) if contract is not None else None
        )
    except (KeyError, TypeError, ValueError, ProtocolReferenceError) as error:
        print(f"error: Invalid contract config: {error}", file=sys.stderr)
        return 2

    arguments_list: list[argparse.Namespace] = []
    for index, client in enumerate(clients, start=1):
        try:
            arguments_list.append(
                config_arguments(
                    path.parent,
                    client,
                    check=check,
                    default_schema=(contract_job[0] if contract_job else None),
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            print(f"error: Invalid clients[{index}]: {error}", file=sys.stderr)
            return 2

    output_dirs = [arguments.output.resolve() for arguments in arguments_list]
    if len(set(output_dirs)) != len(output_dirs):
        raise ConfigurationError("Each client needs its own output directory")
    contract_document = json.loads(contract_job[1]) if contract_job else None
    rendered: list[tuple[argparse.Namespace, dict[str, str]]] = []
    sys.path.insert(0, str(path.parent.resolve()))
    try:
        for arguments in arguments_list:
            document = (
                contract_document
                if contract_job is not None and arguments.schema == contract_job[0]
                else json.loads(arguments.schema.read_text(encoding="utf-8"))
            )
            assert document is not None
            try:
                rendered.append((arguments, _render_client(arguments, document)))
            except (OSError, SyntaxError, UnsupportedSchemaError, ValueError) as error:
                print(f"error: Invalid client: {error}", file=sys.stderr)
                return 2
    finally:
        sys.path.pop(0)

    if contract_job is not None:
        output, _ = contract_job
        for arguments, files in rendered:
            if output.resolve() in {
                (arguments.output / name).resolve() for name in files
            }:
                raise ConfigurationError(
                    f"Contract output {output} is also a generated client file"
                )

    changed_contract: tuple[Path, ...] = ()
    if contract_job is not None:
        output, content = contract_job
        changed_contract = write_generated_files(
            output.parent, {output.name: content}, check=check
        )
    failed = bool(changed_contract)
    if check:
        _report_check(changed_contract, subject="Contract")
    for arguments, files in rendered:
        changed = write_files(arguments.output, files, check=check)
        failed = bool(changed) or failed
        _report_generation(changed, check=check)
    return int(check and failed)


def _render_client(
    arguments: argparse.Namespace,
    document: dict[str, object],
) -> dict[str, str]:
    bindings = tuple(load_binding(name) for name in getattr(arguments, "bindings", ()))
    if arguments.language == "python":
        extras = _extra_python_files(
            getattr(arguments, "extra_files", ()),
            getattr(arguments, "extra_exports", ()),
        )
        options = PythonClientOptions(
            package=arguments.package or arguments.output.name,
            client_name=arguments.client_name,
            api_root=arguments.api_root,
            api_names=dict(arguments.api_name),
            source=arguments.schema.name,
            with_transport=arguments.with_transport,
            extra_files=extras.files,
            extra_exports=extras.exports,
            bindings=bindings,
            contract=arguments.schema,
        )
        return dict(render_python_client(document, options))
    else:
        ts_options = TypeScriptClientOptions(
            client_name=arguments.client_name,
            transport_module=arguments.transport_module,
            api_root=arguments.api_root,
            api_names=dict(arguments.api_name),
            source=arguments.schema.name,
            with_transport=arguments.with_transport,
            bindings=bindings,
            contract=arguments.schema,
        )
        return dict(render_typescript_client(document, ts_options))


def _extra_python_files(
    paths: Sequence[Path], exports: Sequence[str]
) -> _ExtraPythonFiles:
    files: dict[str, str] = {}
    owners: dict[str, str] = {}
    for path in paths:
        if path.suffix != ".py" or path.name in files:
            raise ConfigurationError(f"Invalid or duplicate extra Python file: {path}")
        content = path.read_text(encoding="utf-8")
        files[path.name] = content
        for node in ast.parse(content, filename=str(path)).body:
            names: list[str] = []
            match node:
                case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                    names = [node.name]
                case ast.Assign():
                    names = [
                        target.id
                        for target in node.targets
                        if isinstance(target, ast.Name)
                    ]
                case ast.AnnAssign() if isinstance(node.target, ast.Name):
                    names = [node.target.id]
            for name in names:
                if name in owners:
                    owners[name] = ""
                else:
                    owners[name] = path.stem
    resolved: dict[str, str] = {}
    for name in exports:
        if not name.isidentifier() or not owners.get(name):
            raise ConfigurationError(
                f"Extra export {name!r} must have one definition in extra_files"
            )
        if name in resolved:
            raise ConfigurationError(f"Duplicate extra export: {name}")
        resolved[name] = owners[name]
    return _ExtraPythonFiles(files, resolved)


def _report_generation(changed: Sequence[Path], *, check: bool) -> int:
    if check:
        return _report_check(changed)
    for path in changed:
        print(f"Wrote {path}")
    if not changed:
        print("Client is up to date")
    return 0


def _server(entry: str) -> dict[str, str]:
    name, separator, url = entry.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError(f"Expected name=url, got {entry!r}")
    return {"name": name, "url": url}


def _report_check(changed: Sequence[Path], subject: str = "Client") -> int:
    if not changed:
        print(f"{subject} is up to date")
        return 0
    for path in changed:
        print(f"Out of date: {path}")
    return 1


class _ExtraPythonFiles(NamedTuple):
    files: dict[str, str]
    exports: dict[str, str]


if __name__ == "__main__":
    raise SystemExit(main())
