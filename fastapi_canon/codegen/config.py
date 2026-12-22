import keyword
import tomllib
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import cast

from fastapi_canon.errors import ConfigurationError

from .generators import HttpClient, TargetConfig, load_generator


@dataclass(frozen=True, slots=True, kw_only=True)
class Configuration:
    path: Path
    app: str | None
    contracts: Path
    targets: tuple[TargetConfig, ...]


def load_config(path: Path) -> Configuration:
    path = path.resolve()
    document = tomllib.loads(path.read_text(encoding="utf-8"))
    raw = (
        document.get("tool", {}).get("fastapi-canon", {})
        if path.name == "pyproject.toml"
        else document
    )
    raw = raw.get("codegen", {})
    _keys(raw, {"version", "app", "contracts", "targets"}, "codegen")
    if raw.get("version") != 2:
        raise ConfigurationError(
            "Use codegen version = 2; version 1 domain SDK generation was removed. See docs/06-codegen.md for migration."
        )
    app = raw.get("app")
    if app is not None and (not isinstance(app, str) or not app):
        raise ConfigurationError(
            "codegen.app must name an application or zero-argument factory"
        )
    root = path.parent
    contracts = _path(root, raw.get("contracts", "contracts"))
    values = raw.get("targets")
    if not isinstance(values, dict) or not values:
        raise ConfigurationError("codegen.targets must contain at least one target")
    targets = tuple(_target(root, name, value) for name, value in values.items())
    outputs = [target.output for target in targets if target.output is not None]
    for index, output in enumerate(outputs):
        for other in [contracts, *outputs[index + 1 :]]:
            if (
                output == other
                or output.is_relative_to(other)
                or other.is_relative_to(output)
            ):
                raise ConfigurationError(
                    "Contract and native client output directories must not overlap"
                )
    reports = [
        target.diagnostics for target in targets if target.diagnostics is not None
    ]
    inputs = {
        path,
        *(target.allow_diagnostics for target in targets if target.allow_diagnostics),
    }
    for report in reports:
        if (
            report in inputs
            or reports.count(report) > 1
            or any(
                report == directory or report.is_relative_to(directory)
                for directory in (contracts, *outputs)
            )
        ):
            raise ConfigurationError(
                "Diagnostics reports must be distinct and outside inputs and generated outputs"
            )
    return Configuration(path=path, app=app, contracts=contracts, targets=targets)


def _target(root: Path, name: str, value: object) -> TargetConfig:
    if not name.isidentifier():
        raise ConfigurationError("Target names must be identifiers")
    if not isinstance(value, dict):
        raise ConfigurationError(f"Target {name} must be a table")
    generator = value.get("generator")
    if not isinstance(generator, str) or not generator:
        raise ConfigurationError(f"Target {name} needs a generator name")
    if generator == "external":
        _keys(
            value,
            {"generator", "generate-command", "check-command", "timeout-seconds"},
            name,
        )
        timeout_seconds = value.get("timeout-seconds", 120)
        if type(timeout_seconds) is not int or timeout_seconds <= 0:
            raise ConfigurationError(
                f"Target {name} timeout-seconds must be a positive integer"
            )
        return TargetConfig(
            name=name,
            generator="external",
            generate_command=_command(value.get("generate-command")),
            check_command=_command(value.get("check-command")),
            timeout_seconds=timeout_seconds,
        )
    settings = load_generator(generator).settings
    if not settings:
        raise ConfigurationError(f"Generator {generator} declares no languages")
    language = value.get(
        "language", "typescript" if "typescript" in settings else next(iter(settings))
    )
    if not isinstance(language, str) or language not in settings:
        raise ConfigurationError(
            f"Unsupported language for target {name}; {generator} supports "
            + ", ".join(settings)
        )
    unknown = value.keys() - {"generator", "language", "output"} - settings[language]
    if unknown:
        raise ConfigurationError(
            f"Target {name} does not accept {', '.join(sorted(unknown))} for "
            f"{language} {generator} clients"
        )
    strict = value.get("strict", False)
    if type(strict) is not bool:
        raise ConfigurationError(f"Target {name} strict must be a boolean")
    if generator == "app-sdk" and "include-bundles" in value:
        bundles = value["include-bundles"]
        if (
            not isinstance(bundles, list)
            or not bundles
            or any(not isinstance(item, str) or not item.strip() for item in bundles)
            or len(set(bundles)) != len(bundles)
        ):
            raise ConfigurationError(
                f"Target {name} include-bundles must contain unique nonempty names"
            )
    include = value.get("include-operations")
    if "include-operations" in value and (
        not isinstance(include, list)
        or not include
        or any(not isinstance(item, str) or not item for item in include)
        or len(set(include)) != len(include)
    ):
        raise ConfigurationError(
            f"Target {name} include-operations must contain unique nonempty IDs"
        )
    http = value.get(
        "python-http-client", "httpx2" if generator == "app-sdk" else "httpx"
    )
    if http not in {"httpx", "httpx2"}:
        raise ConfigurationError(
            f"Target {name} python-http-client must be httpx or httpx2"
        )
    bindings = value.get("bindings", [])
    if not isinstance(bindings, list) or any(
        not isinstance(item, str) or not item.strip() for item in bindings
    ):
        raise ConfigurationError(
            f"Target {name} bindings must be a list of socket binding references"
        )
    package = value.get("package", "api_client")
    client = value.get("client-name", "ApiClient")
    if (
        not isinstance(package, str)
        or not all(_valid_identifier(part) for part in package.split("."))
        or not isinstance(client, str)
        or not _valid_identifier(client)
    ):
        raise ConfigurationError(f"Invalid package or client-name for target {name}")
    output = _path(root, value.get("output"))
    diagnostics = _path(root, value["diagnostics"]) if "diagnostics" in value else None
    allow_diagnostics = (
        _path(root, value["allow-diagnostics"])
        if "allow-diagnostics" in value
        else None
    )
    include_operations = tuple(include) if include is not None else None
    generator_options = {key: value[key] for key in value.keys() - _COMMON_KEYS}
    return TargetConfig(
        name=name,
        generator=generator,
        language=language,
        output=output,
        package=package,
        client_name=client,
        http_client=cast(HttpClient, http),
        strict=strict,
        diagnostics=diagnostics,
        allow_diagnostics=allow_diagnostics,
        include_operations=include_operations,
        bindings=tuple(bindings),
        options=MappingProxyType(generator_options),
    )


_COMMON_KEYS = frozenset(
    {
        "generator",
        "language",
        "output",
        "package",
        "client-name",
        "python-http-client",
        "strict",
        "diagnostics",
        "allow-diagnostics",
        "include-operations",
        "bindings",
    }
)


def _valid_identifier(value: str) -> bool:
    return value.isidentifier() and not keyword.iskeyword(value)


def _path(root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigurationError("Output paths must be nonempty strings")
    candidate = root / value
    if any(part.is_symlink() for part in (candidate, *candidate.parents)):
        raise ConfigurationError("Output paths must not traverse symlinks")
    path = candidate.resolve()
    if path == root:
        raise ConfigurationError("Use a dedicated output directory")
    return path


def _command(value: object) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(part, str) and part for part in value)
    ):
        raise ConfigurationError(
            "External targets need nonempty generate-command and check-command argument arrays"
        )
    return tuple(value)


def _keys(value: object, allowed: set[str], owner: str) -> None:
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ConfigurationError(f"Invalid or unknown settings in {owner}")
