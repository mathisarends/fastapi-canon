import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from fastapi_canon.checks import load_applications
from fastapi_canon.checks.policy import Policy, identifier
from fastapi_canon.configuration import config_path
from fastapi_canon.errors import ConfigurationError


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="fastapi-canon new")
    commands = parser.add_subparsers(dest="kind", required=True)
    feature = commands.add_parser("feature", help="Create a feature and its router")
    feature.add_argument("name", help="Python package name such as jobs")
    feature.add_argument(
        "--config", type=Path, help="Use the configured structure layout"
    )
    feature.add_argument(
        "--directory",
        type=Path,
        help="Parent directory for the new package (default src/app/features)",
    )
    args = parser.parse_args(arguments)
    try:
        policy = _policy(args.config)
        name = identifier(args.name)
        directory = args.directory or _directory(policy)
        _create(policy, directory, name)
    except (OSError, ValueError) as error:
        print(f"fastapi-canon new feature: {error}", file=sys.stderr)
        return 2
    return 0


def _policy(path: Path | None) -> Policy:
    config = path or config_path()
    if path or config.is_file():
        (app,) = load_applications([config])
        if app.structure:
            return app.structure
    return Policy((config.resolve().parent / "src",))


def _directory(policy: Policy) -> Path:
    if len(policy.roots) != 1 or len(policy.features) > 1:
        raise ConfigurationError(
            "Multiple roots or feature packages. Pass --directory."
        )
    package = policy.features[0] if policy.features else "app.features"
    directory = policy.roots[0]
    for part in package.split("."):
        directory = directory / part
        if not directory.exists():
            directory.mkdir(parents=True)
            (directory / "__init__.py").touch(exist_ok=False)
    return directory


def _create(policy: Policy, parent: Path, name: str) -> None:
    layer = policy.layers["presentation"]
    router = policy.name("router")
    feature = policy.name("feature")
    directory = parent / name
    if directory.with_suffix(".py").exists():
        raise ConfigurationError(f"Module already exists: {name}.py")
    directory.mkdir(parents=True)
    presentation = directory / layer
    presentation.mkdir()
    for package in (directory, presentation):
        (package / "__init__.py").touch(exist_ok=False)
    (presentation / "router.py").write_text(
        "from fastapi_canon import Router\n\n"
        f'{router} = Router(namespace="{name}", prefix="/{name}")\n',
        encoding="utf-8",
    )
    (directory / "feature.py").write_text(
        f"from fastapi_canon import Feature\n\nfrom .{layer}.router import {router}\n\n"
        f'{feature} = Feature(name="{name}", routers=[{router}])\n',
        encoding="utf-8",
    )
    print(f"Created {directory}. Add {feature} from feature.py to features=.")
