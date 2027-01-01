import keyword
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TypeGuard, cast

from fastapi_canon.configuration import configured_app, read_configuration
from fastapi_canon.errors import ConfigurationError

from .registry import (
    DEFAULT_HTTP_CLIENT,
    SDK_TRANSPORTS,
    HttpClient,
    SdkTransport,
    TargetConfig,
    UnknownFields,
    load_generator,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Configuration:
    path: Path
    app: str | None
    contracts: Path
    targets: tuple[TargetConfig, ...]


def load_config(path: Path) -> Configuration:  # noqa: C901 -- validates each setting in order
    path = path.resolve()
    document = read_configuration(path)
    raw = document.codegen
    _keys(raw, {"version", "app", "contracts", "targets"}, "codegen")
    assert isinstance(raw, dict)
    if raw.get("version") != 2:
        raise ConfigurationError(
            "Use codegen version = 2; version 1 domain SDK generation was "
            "removed. Configure an app SDK under [codegen.targets.<name>]."
        )
    app = configured_app(document)
    if app is not None and (not isinstance(app, str) or not app.strip()):
        key = "app" if document.app is not None else "codegen.app"
        raise ConfigurationError(
            f"{key} must name an application or zero-argument factory"
        )
    root = path.parent
    contracts = _path(root, raw.get("contracts", "contracts"))
    values = raw.get("targets")
    if not isinstance(values, dict) or not values:
        raise ConfigurationError("codegen.targets must contain at least one target")
    targets = tuple(_target(root, name, value) for name, value in values.items())
    outputs: list[Path] = []
    for target in targets:
        output = target.output
        if output is None:
            continue
        if target.generator == "app-sdk" and target.language == "python":
            output = _path(root, str(output.joinpath(*target.package.split("."))))
        outputs.append(output)
    for index, output in enumerate(outputs):
        for other in [contracts, *outputs[index + 1 :]]:
            if (
                output == other
                or output.is_relative_to(other)
                or other.is_relative_to(output)
            ):
                raise ConfigurationError(
                    "Contract and client output directories must not overlap"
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
                "Diagnostics reports must be distinct and outside inputs and "
                "generated outputs"
            )
    return Configuration(path=path, app=app, contracts=contracts, targets=targets)


def _target(root: Path, name: str, value: object) -> TargetConfig:  # noqa: C901, PLR0912 -- validates each setting in order
    if not name.isidentifier():
        raise ConfigurationError("Target names must be identifiers")
    if not isinstance(value, dict):
        raise ConfigurationError(f"Target {name} must be a table")
    generator = value.get("generator", "app-sdk")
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
    app_settings = value if generator == "app-sdk" else {}
    transports = _transports(name, language, app_settings)
    include_operations = _selection(name, value, "include-operations", label="IDs")
    http = value.get(
        "python-http-client", DEFAULT_HTTP_CLIENT if generator == "app-sdk" else "httpx"
    )
    if http not in ("httpx", "httpx2"):
        raise ConfigurationError(
            f"Target {name} python-http-client must be httpx or httpx2"
        )
    unknown_fields = app_settings.get("unknown-fields", "ignore")
    if unknown_fields not in ("ignore", "keep"):
        raise ConfigurationError(f"Target {name} unknown-fields must be ignore or keep")
    bindings = value.get("bindings", [])
    if not isinstance(bindings, list) or any(
        not isinstance(item, str) or not item.strip() for item in bindings
    ):
        raise ConfigurationError(
            f"Target {name} bindings must be a list of socket binding references"
        )
    package = value.get("package", "api_client")
    default_client = (
        "Client" if language == "typescript" and generator == "app-sdk" else "ApiClient"
    )
    client = value.get("client-name", default_client)
    package_name = app_settings.get("package-name", "app-client")
    if not isinstance(package_name, str):
        raise ConfigurationError(f"Invalid SDK package-name: {package_name!r}")
    if not _valid_module(package) or not _valid_name(client):
        raise ConfigurationError(f"Invalid package or client-name for target {name}")
    output = _path(
        root,
        value.get("output"),
        allow_root=generator == "app-sdk" and language == "python",
    )
    diagnostics = _path(root, value["diagnostics"]) if "diagnostics" in value else None
    allow_diagnostics = (
        _path(root, value["allow-diagnostics"])
        if "allow-diagnostics" in value
        else None
    )
    common_keys = _COMMON_KEYS | _SDK_KEYS if generator == "app-sdk" else _COMMON_KEYS
    generator_options = {key: value[key] for key in value.keys() - common_keys}
    return TargetConfig(
        name=name,
        generator=generator,
        language=language,
        output=output,
        package=package,
        package_name=package_name,
        transports=transports,
        include_tags=_selection(
            name, app_settings, "include-tags", label="OpenAPI tags"
        ),
        include_features=_selection(
            name, app_settings, "include-features", label="names"
        ),
        operation_names=_aliases(app_settings, "operation-names"),
        model_names=_aliases(app_settings, "model-names"),
        client_name=client,
        http_client=cast(HttpClient, http),
        unknown_fields=cast(UnknownFields, unknown_fields),
        strict=_flag(name, value, "strict"),
        diagnostics=diagnostics,
        allow_diagnostics=allow_diagnostics,
        include_operations=include_operations,
        bindings=tuple(bindings),
        tanstack_query=_flag(name, app_settings, "tanstack-query"),
        options=MappingProxyType(generator_options),
    )


_SDK_KEYS = frozenset(
    {
        "package-name",
        "transports",
        "include-features",
        "include-tags",
        "operation-names",
        "model-names",
        "unknown-fields",
        "tanstack-query",
    }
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


def _transports(
    name: str, language: str, settings: Mapping[str, object]
) -> tuple[SdkTransport, ...] | None:
    values = _selection(name, settings, "transports", label="names")
    if values is None:
        return None
    allowed = SDK_TRANSPORTS
    if unknown := set(values).difference(allowed):
        raise ConfigurationError(
            f"Target {name} has unsupported {language} transports: "
            f"{', '.join(sorted(unknown))}. "
            f"Choose from {', '.join(allowed)}"
        )
    if "websocket" not in values and "bindings" in settings:
        raise ConfigurationError(f"Target {name} bindings need the websocket transport")
    if "sse" not in values:
        for option in ("strict", "diagnostics", "allow-diagnostics"):
            if option in settings:
                raise ConfigurationError(
                    f"Target {name} {option} needs the sse transport"
                )
    if "http" not in values and "sse" not in values:
        for option in ("include-tags", "include-operations"):
            if option in settings:
                raise ConfigurationError(f"Target {name} {option} needs http or sse")
    return cast(tuple[SdkTransport, ...], values)


def _flag(name: str, settings: Mapping[str, object], key: str) -> bool:
    value = settings.get(key, False)
    if type(value) is not bool:
        raise ConfigurationError(f"Target {name} {key} must be a boolean")
    return value


def _selection(
    name: str, settings: Mapping[str, object], key: str, *, label: str
) -> tuple[str, ...] | None:
    if key not in settings:
        return None
    values = settings[key]
    if not _unique_texts(values):
        raise ConfigurationError(
            f"Target {name} {key} must contain unique nonempty {label}"
        )
    return tuple(values)


def _unique_texts(values: object) -> TypeGuard[list[str]]:
    if not isinstance(values, list) or not values:
        return False
    if any(not isinstance(item, str) or not item.strip() for item in values):
        return False
    return len(set(values)) == len(values)


def _aliases(settings: Mapping[str, object], key: str) -> Mapping[str, str]:
    aliases = settings.get(key, {})
    if not isinstance(aliases, dict) or any(
        not isinstance(value, str) or not value.strip() for value in aliases.values()
    ):
        raise ConfigurationError(f"{key} must map contract names to SDK names")
    return MappingProxyType(aliases)


def _valid_module(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and all(map(_valid_identifier, value.split(".")))


def _valid_name(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _valid_identifier(value)


def _valid_identifier(value: str) -> bool:
    return value.isidentifier() and not keyword.iskeyword(value)


def _path(root: Path, value: object, *, allow_root: bool = False) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigurationError("Output paths must be nonempty strings")
    candidate = root / value
    if any(part.is_symlink() for part in (candidate, *candidate.parents)):
        raise ConfigurationError("Output paths must not traverse symlinks")
    path = candidate.resolve()
    if path == root and not allow_root:
        raise ConfigurationError("Use a dedicated output directory")
    return path


def _command(value: object) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(part, str) and part for part in value)
    ):
        raise ConfigurationError(
            "External targets need nonempty generate-command and check-command "
            "argument arrays"
        )
    return tuple(value)


def _keys(value: object, allowed: set[str], owner: str) -> None:
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ConfigurationError(f"Invalid or unknown settings in {owner}")
