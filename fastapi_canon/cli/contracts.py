import argparse
import difflib
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from fastapi_canon.codegen import contract_kinds
from fastapi_canon.contracts.export import export_contracts
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import open_application

from .application import application_target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fastapi-canon contracts")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser(
        "export", help="Export registered application contracts"
    )
    export.add_argument(
        "--app",
        help="module:attribute of an app or zero-argument app factory",
    )
    export.add_argument(
        "--config",
        type=Path,
        action="append",
        help="Read app from fastapi-canon.toml or pyproject.toml",
    )
    export.add_argument("--output-dir", required=True, type=Path)
    export.add_argument(
        "--kind",
        action="append",
        help="Contract kind such as openapi or openrpc; repeat for several",
    )
    export.add_argument(
        "--base-url", default="{baseUrl}", help="Public WebSocket origin or template"
    )
    export.add_argument(
        "--check", action="store_true", help="Check drift without writing"
    )
    export.add_argument(
        "--diff", action="store_true", help="Show drift; implies --check"
    )
    args = parser.parse_args(argv)
    try:
        kinds = tuple(args.kind) if args.kind else None
        reference, root = application_target(args.app, args.config)
        with open_application(reference, root=root) as app:
            contracts = export_contracts(app, kinds=kinds, base_url=args.base_url)
        if contracts.openapi is not None:
            from fastapi_canon.codegen.openapi import validate_contract

            validate_contract(contracts.openapi)
        missing = set(args.kind or ()) - contracts.documents.keys()
        if missing:
            raise ConfigurationError(
                "No registered endpoints for: " + ", ".join(sorted(missing))
            )
        outputs = {
            args.output_dir / f"{kind}.json": json.dumps(
                document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
            )
            + "\n"
            for kind, document in contracts.documents.items()
        }
        owned = set(kinds) if kinds is not None else contract_kinds()
        for kind in sorted(owned - contracts.documents.keys()):
            path = args.output_dir / f"{kind}.json"
            if path.exists():
                outputs[path] = ""
        for path in outputs:
            if any(parent.is_symlink() for parent in (path, *path.parents)):
                raise ConfigurationError(
                    f"Contract output must not traverse symlinks: {path}"
                )
            if path.exists() and not path.is_file():
                raise ConfigurationError(
                    f"Contract output is not a regular file: {path}"
                )
        changed = False
        for path, content in outputs.items():
            previous = path.read_text(encoding="utf-8") if path.exists() else ""
            if path.exists() and previous == content:
                continue
            changed = True
            if args.check or args.diff:
                print(f"Out of date: {path}")
                if args.diff:
                    print(
                        "".join(
                            difflib.unified_diff(
                                previous.splitlines(True),
                                content.splitlines(True),
                                fromfile=str(path),
                                tofile=str(path),
                            )
                        ),
                        end="",
                    )
            else:
                if content:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content, encoding="utf-8", newline="\n")
                else:
                    path.unlink()
        return int(changed and (args.check or args.diff))
    except Exception as exc:  # noqa: BLE001 -- application exports may fail; return the CLI failure status
        print(f"fastapi-canon contracts export: {exc}", file=sys.stderr)
        return 2
