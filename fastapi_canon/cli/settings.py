import argparse
import asyncio
import sys
from collections.abc import Iterator, Sequence
from contextlib import redirect_stdout
from pathlib import Path
from typing import NamedTuple

from fastapi import FastAPI
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from fastapi_canon.checks import load_settings_export
from fastapi_canon.composition import Application, Worker
from fastapi_canon.composition.checks import prepare_standalone_container
from fastapi_canon.composition.configuration import CompositionConfig
from fastapi_canon.composition.environment import (
    conflicting_fields,
    environment_fields,
    settings_keys,
)
from fastapi_canon.composition.installation import (
    installed_composition,
    integration_finalizers,
)
from fastapi_canon.composition.runtime import standalone_container
from fastapi_canon.configuration import config_path
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.targets import application_path, resolve_target

from .application import one_config
from .dotenv import dotenv_entry
from .outputs import update_output


def main(arguments: Sequence[str]) -> int:
    args = _parser().parse_args(arguments)
    try:
        if args.action == "check":
            with redirect_stdout(sys.stderr), application_path(Path.cwd()):
                composition = _composition(args.target, root=Path.cwd())
                names = asyncio.run(_validate(composition))
            print(f"Validated {len(names)} settings bindings{':' if names else '.'}")
            for name in names:
                print(f"  {name}")
            return 0
        return _export(args)
    except FeatureConfigurationError as error:
        print(error, file=sys.stderr)
        return 1
    except (ConfigurationError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 -- application providers and teardown may expose secrets
        print(f"Cannot load settings ({type(error).__name__})", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon settings",
        description=(
            "Inspect settings from Canon Applications and Workers. Imports and "
            "target factories run application code."
        ),
        epilog=(
            "Exit codes: 0 success, 1 invalid settings or providers, or an outdated "
            "template, 2 target or output error."
        ),
    )
    commands = parser.add_subparsers(dest="action", required=True)
    export = commands.add_parser(
        "export", help="Write a dotenv template without resolving settings"
    )
    export.add_argument(
        "targets",
        nargs="*",
        metavar="target",
        help="module:attribute for an Application, Worker, built FastAPI app or "
        "synchronous factory. "
        "Default: targets under [settings] in the project configuration, otherwise "
        "its app and workers",
    )
    export.add_argument(
        "--config",
        type=Path,
        action="append",
        help="Read targets and output from fastapi-canon.toml or pyproject.toml",
    )
    export.add_argument(
        "--output",
        type=Path,
        help="Create this file, or compare it with --check. Without targets, the "
        "default is output under [settings], which each export replaces",
    )
    export.add_argument(
        "--check", action="store_true", help="Check drift without writing"
    )
    export.add_argument(
        "--diff", action="store_true", help="Show drift; implies --check"
    )
    check = commands.add_parser("check", help="Resolve settings and their dependencies")
    check.add_argument(
        "target",
        help="module:attribute for an Application, Worker, built FastAPI app or "
        "synchronous factory",
    )
    return parser


def _export(args: argparse.Namespace) -> int:
    targets, output = tuple(args.targets), args.output
    path = one_config(args.config)
    root = Path.cwd() if path is None else path.parent
    if not targets:
        path = path or config_path()
        if not path.is_file():
            raise ConfigurationError("Pass a target or --config")
        configured = load_settings_export(path)
        targets, output = configured.targets, output or configured.output
        root = path.resolve().parent
    report_only = args.check or args.diff
    if report_only and output is None:
        raise ConfigurationError(
            "--check and --diff need --output, or output under [settings] when you "
            "pass no target"
        )
    with redirect_stdout(sys.stderr), application_path(root):
        models: list[type[BaseModel]] = []
        for target in targets:
            models.extend(asyncio.run(_models(_composition(target, root=root))))
    template = "".join(_template(models))
    if output is None:
        sys.stdout.write(template)
    elif args.output is None or report_only:
        changed = update_output(
            output, template, report_only=report_only, diff=args.diff
        )
        return int(changed and report_only)
    else:
        _create(output, template)
    return 0


def _create(path: Path, template: str) -> None:
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(template)
    except FileExistsError:
        raise ConfigurationError(
            f"{path} already exists. Compare it with --check, or set output under "
            "[settings] to replace it on each export."
        ) from None


def _composition(reference: str, *, root: Path) -> CompositionConfig:
    match resolve_target(reference, root=root).value:
        case Worker() as worker:
            return worker.composition
        case Application() as application:
            return application
        case FastAPI() as app if composition := installed_composition(app):
            return composition
        case _:
            raise ConfigurationError(
                f"{reference} is not an Application, a Worker or a FastAPI app built "
                "from one. Pass one of them. For a configured settings export, set "
                "targets under [tool.fastapi-canon.settings] in pyproject.toml or "
                "[settings] in fastapi-canon.toml."
            )


async def _validate(composition: CompositionConfig) -> list[str]:
    async with standalone_container(composition) as container:
        return [key.type_hint.__name__ for key in settings_keys(container)]


async def _models(composition: CompositionConfig) -> list[type[BaseModel]]:
    finalizers = integration_finalizers(composition)
    prepared = None
    try:
        prepared = prepare_standalone_container(composition)
        return [key.type_hint for key in settings_keys(prepared)]
    finally:
        await finalizers.close(prepared)


class _Declaration(NamedTuple):
    model: type[BaseModel]
    field: FieldInfo


def _template(models: Sequence[type[BaseModel]]) -> Iterator[str]:
    seen: dict[str, _Declaration] = {}
    for model in models:
        header = True
        for variable in environment_fields(model):
            if previous := seen.get(variable.name):
                if conflicting_fields(previous.field, variable.field):
                    raise FeatureConfigurationError(
                        f"{previous.model.__name__} and {model.__name__} declare "
                        f"{variable.name} differently. Align the fields or export "
                        "the targets to separate files."
                    )
                continue
            if header:
                if seen:
                    yield "\n"
                yield f"# {model.__name__}\n"
                header = False
            seen[variable.name] = _Declaration(model, variable.field)
            yield dotenv_entry(variable)
