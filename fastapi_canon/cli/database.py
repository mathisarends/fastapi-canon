import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from fastapi_canon.checks import load_applications
from fastapi_canon.errors import ConfigurationError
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
        root = path.resolve().parent
        target = _configured_target(path) if args.database is None else args.database
        with application_path(root):
            run_operation(target, args, root=root)
    except Exception as error:  # noqa: BLE001 -- application loading and database drivers fail independently
        print(f"Database command failed: {error}", file=sys.stderr)
        return 2
    return 0


def _configured_target(path: Path) -> str:
    (application,) = load_applications([path])
    if application.database is None:
        raise ConfigurationError(
            f"{application.path}: name the app or Database in [database] target, "
            "or pass --database"
        )
    return application.database
