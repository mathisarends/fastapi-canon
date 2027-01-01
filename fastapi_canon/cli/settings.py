import argparse
import asyncio
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import redirect_stdout
from pathlib import Path
from typing import get_args

from dishka import AsyncContainer
from pydantic import Secret, SecretBytes, SecretStr
from pydantic.fields import FieldInfo

from fastapi_canon.composition import Application, Worker
from fastapi_canon.composition.checks import prepare_standalone_container
from fastapi_canon.composition.configuration import CompositionConfig
from fastapi_canon.composition.environment import (
    EnvironmentField,
    environment_fields,
    settings_keys,
)
from fastapi_canon.composition.installation import integration_finalizers
from fastapi_canon.composition.runtime import standalone_container
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.targets import application_path, resolve_target


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon settings",
        description=(
            "Inspect settings from a Canon Application or Worker. Imports and "
            "target factories run application code."
        ),
        epilog=(
            "Exit codes: 0 success, 1 invalid settings or providers, "
            "2 target or output error."
        ),
    )
    parser.set_defaults(output=None)
    commands = parser.add_subparsers(dest="action", required=True)
    export = commands.add_parser(
        "export", help="Print a dotenv template without resolving settings"
    )
    export.add_argument(
        "--output", type=Path, help="Create a new file instead of printing"
    )
    check = commands.add_parser("check", help="Resolve settings and their dependencies")
    for command in (export, check):
        command.add_argument(
            "target",
            help="module:attribute for an Application, Worker or synchronous factory",
        )
    args = parser.parse_args(arguments)
    try:
        with redirect_stdout(sys.stderr), application_path(Path.cwd()):
            target = resolve_target(args.target, root=Path.cwd()).value
            if isinstance(target, Worker):
                target = target.composition
            elif not isinstance(target, Application):
                raise ConfigurationError("Expected an Application or Worker")
            result = asyncio.run(_run(target, check=args.action == "check"))
        if args.output is None:
            sys.stdout.write(result)
        else:
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(result)
    except FeatureConfigurationError as error:
        print(error, file=sys.stderr)
        return 1
    except (ConfigurationError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 -- application providers and teardown may expose secrets
        print(f"Cannot load settings ({type(error).__name__})", file=sys.stderr)
        return 2
    return 0


async def _run(composition: CompositionConfig, *, check: bool) -> str:
    if check:
        async with standalone_container(composition) as container:
            count = len(tuple(settings_keys(container)))
            return f"Validated {count} settings bindings.\n"
    finalizers = integration_finalizers(composition)
    prepared = None
    try:
        prepared = prepare_standalone_container(composition)
        return "".join(_template(prepared))
    finally:
        await finalizers.close(prepared)


def _template(container: AsyncContainer) -> Iterator[str]:
    seen: set[str] = set()
    for key in settings_keys(container):
        header = True
        for variable in environment_fields(key.type_hint):
            if variable.name in seen:
                continue
            if header:
                if seen:
                    yield "\n"
                yield f"# {key.type_hint.__name__}\n"
                header = False
            seen.add(variable.name)
            yield _entry(variable)


def _entry(variable: EnvironmentField) -> str:
    name, field = variable.name, variable.field
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
        raise ConfigurationError(f"Invalid dotenv variable name {name!r}")
    description = " ".join((field.description or "").splitlines())
    comment = f"# {description}\n" if description else ""
    kind = _kind(field.annotation)
    required = "Required" if field.is_required() else "Optional"
    default = _default(field) if field.repr and kind != "secret" else None
    marker = "" if field.is_required() or default is not None else "# "
    return f"{comment}# {required} | {kind}\n{marker}{name}={default or ''}\n"


def _kind(annotation: object) -> str:
    if isinstance(annotation, type) and issubclass(
        annotation, (SecretStr, SecretBytes, Secret)
    ):
        return "secret"
    if any(_kind(arg) == "secret" for arg in get_args(annotation)):
        return "secret"
    names = {int: "integer", float: "number", bool: "boolean", str: "string"}
    return names.get(annotation, "value") if isinstance(annotation, type) else "value"


def _default(field: FieldInfo) -> str | None:
    value = field.default
    if type(value) is not field.annotation:
        return None
    match value:
        case bool():
            return str(value).lower()
        case int() | float():
            return str(value)
        case str() if "\n" not in value and "\r" not in value and "$" not in value:
            return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
        case _:
            return None
