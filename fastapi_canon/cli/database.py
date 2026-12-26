import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from fastapi_canon.checks import load_database_target
from fastapi_canon.configuration import DatabaseTargetKind, config_path
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.database.commands import add_operations, run_operation
from fastapi_canon.targets import application_path, resolve_reference

from .application import installed_application, one_config


def main(argv: Sequence[str] | None = None) -> int:
    # smelt: ignore-next[layout/forbidden-docstring] -- the command list shows it
    """Inspect feature tables and manage Alembic revisions."""
    parser = argparse.ArgumentParser(prog="fastapi-canon db")
    parser.add_argument(
        "--config",
        action="append",
        type=Path,
        help="fastapi-canon.toml or pyproject.toml naming the target in [database] "
        "(default: fastapi-canon.toml, otherwise pyproject.toml)",
    )
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--app", help="module:app or a zero-argument app factory")
    targets.add_argument("--database", help="module:attribute of a Database instance")
    add_operations(parser)
    args = parser.parse_args(argv)
    try:
        kind: DatabaseTargetKind
        path = one_config(args.config) or config_path()
        if args.app is not None:
            kind, target = "app", args.app
        elif args.database is not None:
            kind, target = "database", args.database
        else:
            kind, target = load_database_target(path)
        root = path.resolve().parent
        if kind == "app":
            with installed_application(target, root=root) as app:
                run_operation(app, args)
        else:
            from fastapi_canon.integrations.database.database import Database  # noqa: PLC0415 -- load only the requested command

            with application_path(root):
                value = resolve_reference(target, root=root)
                if not isinstance(value, Database):
                    raise ConfigurationError(
                        "--database must refer to a Database instance"
                    )
                run_operation(value, args)
    except Exception as error:  # noqa: BLE001 -- application loading and database drivers fail independently
        print(f"Database command failed: {error}", file=sys.stderr)
        return 2
    return 0
