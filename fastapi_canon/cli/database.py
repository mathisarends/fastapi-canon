from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi_canon.checks import load_database_target
from fastapi_canon.configuration import DatabaseTargetKind, config_path
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import application_path, resolve_reference

from .application import installed_application, one_config

if TYPE_CHECKING:
    from fastapi_canon.integrations.database.database import TableInfo


def main(argv: Sequence[str] | None = None) -> int:
    # smelt: ignore-next[layout/forbidden-docstring] -- the command list shows it
    """List declared tables, owners and foreign keys offline."""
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
    commands = parser.add_subparsers(required=True)
    commands.add_parser(
        "tables", help="List declared tables, owners and foreign keys offline"
    )
    args = parser.parse_args(argv)
    try:
        from fastapi_canon.integrations.database.database import (  # noqa: PLC0415 -- help works without SQLAlchemy
            Database,
            table_rows,
        )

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
                rows = table_rows(app)
        else:
            with application_path(root):
                value = resolve_reference(target, root=root)
                if not isinstance(value, Database):
                    raise ConfigurationError(
                        "--database must refer to a Database instance"
                    )
                rows = table_rows(value)
        _print_tables(rows)
    except Exception as error:  # noqa: BLE001 -- application targets can raise arbitrary errors
        print(f"Database command failed: {error}", file=sys.stderr)
        return 2
    return 0


def _print_tables(tables: Sequence[TableInfo]) -> None:
    rows = [("Feature", "Table", "References")]
    rows.extend(
        (entry.feature, entry.name, ", ".join(entry.references) or "-")
        for entry in tables
    )
    feature_width = max(len(row[0]) for row in rows)
    table_width = max(len(row[1]) for row in rows)
    for owner, name, references in rows:
        print(f"{owner:<{feature_width}}  {name:<{table_width}}  {references}")
