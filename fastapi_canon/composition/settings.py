from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from inspect import Parameter, signature
from typing import Any, TypedDict, cast, get_type_hints

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    BuiltinIntegration,
    DatabaseIntegration,
    DeclaredPort,
    DeclaredTables,
    Integration,
    IntegrationPart,
    McpIntegration,
    McpPart,
    SqlTable,
    TelemetryIntegration,
    TelemetryPart,
    WebRtcIntegration,
    WebRtcPart,
    integration_kind,
)


class Inherit(Enum):
    DEFAULT = "inherit"

    def __repr__(self) -> str:
        return self.value


def expose_settings[Func: Callable[..., Any]](
    settings: type, *, default: object, defaults: Mapping[str, object] | None = None
) -> Callable[[Func], Func]:
    def decorate(function: Func) -> Func:
        original = signature(function)
        parameters = [
            item
            for item in original.parameters.values()
            if item.kind is not Parameter.VAR_KEYWORD
        ]
        parameters.extend(
            Parameter(
                name,
                Parameter.KEYWORD_ONLY,
                annotation=annotation,
                default=defaults.get(name, default) if defaults else default,
            )
            for name, annotation in get_type_hints(settings).items()
        )
        function.__dict__["__signature__"] = original.replace(parameters=parameters)
        return function

    return decorate


class FeatureSettings(TypedDict, total=False):
    tables: Sequence[type | SqlTable]
    instrumentation: Sequence[type | TelemetryPart]
    mcp: Sequence[McpPart]
    webrtc: Sequence[WebRtcPart]
    integrations: Sequence[IntegrationPart]


class AppSettings(TypedDict, total=False):
    database: DatabaseIntegration | None
    telemetry: TelemetryIntegration | None
    mcp: McpIntegration | None
    webrtc: WebRtcIntegration | None
    integrations: Sequence[Integration]


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureContributions:
    tables: tuple[type | SqlTable, ...]
    instrumentation: tuple[type | TelemetryPart, ...]
    mcp: tuple[McpPart, ...]
    webrtc: tuple[WebRtcPart, ...]
    integrations: tuple[IntegrationPart, ...]
    all_integrations: tuple[IntegrationPart, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class AppServices:
    database: DatabaseIntegration | None
    telemetry: TelemetryIntegration | None
    mcp: McpIntegration | None
    webrtc: WebRtcIntegration | None
    integrations: tuple[Integration, ...]
    all_integrations: tuple[Integration, ...]


_FEATURE_OPTIONS: Mapping[type[Integration], str] = {
    DatabaseIntegration: "tables",
    TelemetryIntegration: "instrumentation",
    McpIntegration: "mcp",
    WebRtcIntegration: "webrtc",
}
_APP_OPTIONS: Mapping[type[Integration], str] = {
    DatabaseIntegration: "database",
    TelemetryIntegration: "telemetry",
    McpIntegration: "mcp",
    WebRtcIntegration: "webrtc",
}


def feature_contributions(
    settings: FeatureSettings, *, owner: str
) -> FeatureContributions:
    _reject_unknown(settings, FeatureSettings.__optional_keys__, target="Feature()")
    tables = _sequence(settings.get("tables", ()), f"{owner} tables")
    instrumentation = _sequence(
        settings.get("instrumentation", ()), f"{owner} instrumentation"
    )
    mounts = _instances(settings.get("mcp", ()), McpPart, f"{owner} mcp")
    sessions = _instances(settings.get("webrtc", ()), WebRtcPart, f"{owner} webrtc")
    custom = _custom_parts(settings.get("integrations", ()), f"{owner} integrations")
    parts: list[IntegrationPart] = []
    if tables:
        parts.append(DeclaredTables(tables))
    parts.extend(_instrumentation(instrumentation, f"{owner} instrumentation"))
    parts.extend((*mounts, *sessions, *custom))
    _reject_repeated(parts, owner)
    return FeatureContributions(
        tables=tables,
        instrumentation=instrumentation,
        mcp=mounts,
        webrtc=sessions,
        integrations=custom,
        all_integrations=tuple(parts),
    )


def app_services(
    settings: AppSettings, *, requested: Iterable[type[Integration]] = ()
) -> AppServices:
    _reject_unknown(settings, AppSettings.__optional_keys__, target="Composition()")
    configured: dict[str, Integration] = {}
    for kind, name in _APP_OPTIONS.items():
        value = settings.get(name)
        if value is None:
            continue
        if not isinstance(value, kind):
            raise FeatureConfigurationError(
                f"{name} cannot be a {type(value).__name__}"
            )
        configured[name] = value
    custom = list(_custom_integrations(settings.get("integrations", ())))
    enabled = enabled_kinds((*configured.values(), *custom))
    for kind in dict.fromkeys(requested):
        if not kind.auto_enable or integration_kind(kind) in enabled:
            continue
        if issubclass(kind, BuiltinIntegration):
            configured[_APP_OPTIONS[integration_kind(kind)]] = kind()
        else:
            custom.append(kind())
    ordered = [configured[name] for name in _APP_OPTIONS.values() if name in configured]
    return AppServices(
        database=cast(DatabaseIntegration | None, configured.get("database")),
        telemetry=cast(TelemetryIntegration | None, configured.get("telemetry")),
        mcp=cast(McpIntegration | None, configured.get("mcp")),
        webrtc=cast(WebRtcIntegration | None, configured.get("webrtc")),
        integrations=tuple(custom),
        all_integrations=(*ordered, *custom),
    )


def isolated_settings(settings: AppSettings, *, inherited: AppSettings) -> AppSettings:
    _reject_unknown(settings, AppSettings.__optional_keys__, target="for_test()")
    explicit = {
        key: value for key, value in settings.items() if value is not Inherit.DEFAULT
    }
    return cast(AppSettings, {**inherited, **explicit})


def enabled_kinds(
    integrations: Iterable[Integration],
) -> frozenset[type[Integration]]:
    return frozenset(integration_kind(type(item)) for item in integrations)


def contribution_name(part: IntegrationPart) -> str:
    option = _FEATURE_OPTIONS.get(integration_kind(part.integration))
    return type(part).__name__ if option is None else f"{option}="


def missing_integration_hint(kind: type[Integration]) -> str:
    option = _APP_OPTIONS.get(integration_kind(kind))
    if option is None:
        return f"Pass integrations=[{kind.__name__}(...)] to Composition."
    return f"Pass {option}= to Composition."


def _reject_unknown(
    settings: Mapping[str, object], known: Iterable[str], *, target: str
) -> None:
    for name in settings:
        if name not in known:
            raise TypeError(f"{target} got an unexpected keyword argument {name!r}")


def _instances[ItemT](
    values: Sequence[ItemT], kind: type[ItemT], name: str
) -> tuple[ItemT, ...]:
    items = _sequence(values, name)
    for index, item in enumerate(items):
        if not isinstance(item, kind):
            raise FeatureConfigurationError(
                f"{name}[{index}] cannot be a {type(item).__name__}"
            )
    return items


def _custom_parts(
    values: Sequence[IntegrationPart], name: str
) -> tuple[IntegrationPart, ...]:
    parts = _sequence(values, name)
    for index, part in enumerate(parts):
        owner = getattr(type(part), "integration", None)
        if not isinstance(owner, type) or not issubclass(owner, Integration):
            raise FeatureConfigurationError(
                f"{name}[{index}] must be an integration part"
            )
        option = _FEATURE_OPTIONS.get(integration_kind(owner))
        if option is not None:
            raise FeatureConfigurationError(f"{name}[{index}] belongs in {option}=")
    return parts


def _custom_integrations(values: Sequence[Integration]) -> tuple[Integration, ...]:
    integrations = _sequence(values, "integrations")
    seen: set[type[Integration]] = set()
    for index, item in enumerate(integrations):
        if not isinstance(item, Integration):
            raise FeatureConfigurationError(
                f"integrations[{index}] must be an Integration instance"
            )
        option = _APP_OPTIONS.get(integration_kind(type(item)))
        if option is not None:
            raise FeatureConfigurationError(
                f"integrations[{index}] belongs in {option}="
            )
        if type(item) in seen:
            raise FeatureConfigurationError(
                f"integrations enables {type(item).__name__} again"
            )
        seen.add(type(item))
    return integrations


def _sequence[ItemT](values: Sequence[ItemT], name: str) -> tuple[ItemT, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str | bytes):
        raise FeatureConfigurationError(f"{name} must be a sequence")
    return tuple(values)


def _instrumentation(
    values: tuple[type | TelemetryPart, ...], name: str
) -> list[IntegrationPart]:
    parts: list[IntegrationPart] = []
    for index, value in enumerate(values):
        match value:
            case TelemetryPart():
                parts.append(value)
            case type():
                parts.append(DeclaredPort(value))
            case _:
                raise FeatureConfigurationError(
                    f"{name}[{index}] must be a class or Instrumentation"
                )
    return parts


def _reject_repeated(parts: Sequence[IntegrationPart], owner: str) -> None:
    identities = {id(part) for part in parts}
    if len(identities) != len(parts):
        raise FeatureConfigurationError(f"{owner} duplicates an earlier integration")
