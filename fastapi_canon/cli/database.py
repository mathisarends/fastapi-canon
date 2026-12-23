import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from fastapi_canon.checks import load_database_target
from fastapi_canon.integrations.database.commands import add_operations, run_operation

from .application import application_path


def main(argv: Sequence[str] | None = None) -> int:
    # smelt: ignore-next[layout/forbidden-docstring] -- the command list shows it
    """Inspect feature tables and manage Alembic revisions."""
    parser = argparse.ArgumentParser(prog="fastapi-canon db")
    parser.add_argument(
        "--config",
        type=Path,
        help="fastapi-canon.toml or pyproject.toml naming the target in [database] "
        "(default: fastapi-canon.toml, otherwise pyproject.toml)",
    )
    parser.add_argument(
        "--database",
        help="Override the configured module:attribute of an app or Database",
    )
    add_operations(parser)
    args = parser.parse_args(argv)
    try:
        path = args.config or (
            Path("fastapi-canon.toml")
            if Path("fastapi-canon.toml").exists()
            else Path("pyproject.toml")
        )
        target = load_database_target(path) if args.database is None else args.database
        with application_path(path.resolve().parent):
            run_operation(target, args)
    except Exception as error:  # noqa: BLE001 -- application loading and database drivers fail independently
        print(f"Database command failed: {error}", file=sys.stderr)
        return 2
    return 0
