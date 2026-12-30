from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, TypedDict, cast

from fastapi import APIRouter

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
    WebRTCIntegration,
    integration_kind,
)
from fastapi_canon.validation import is_single_line

if TYPE_CHECKING:
    from .inputs import Database, Mcp, Telemetry, WebRTC


class Inherit(Enum):
    DEFAULT = "inherit"

    def __repr__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureContributions:
    tables: tuple[type | SqlTable, ...]
    instrumentation: tuple[type | TelemetryPart, ...]
    mcp_mounts: tuple[McpPart, ...]
    integrations: tuple[IntegrationPart, ...]
    _builtin_parts: tuple[IntegrationPart, ...]


@dataclass(frozen=True, slots=True)
class SharedWebSocket:
    router: APIRouter
    owners: Mapping[str, str]

    @property
    def features(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.owners.values()))


@dataclass(frozen=True, slots=True, kw_only=True)
class AppServices:
    database: Database | None
    telemetry: Telemetry | None
    mcp: Mcp | None
    webrtc: WebRTC | None
    integrations: tuple[Integration, ...]
    all_integrations: tuple[Integration, ...]


_FEATURE_OPTIONS: Mapping[type[Integration], str] = {
    DatabaseIntegration: "tables",
    TelemetryIntegration: "instrumentation",
    McpIntegration: "mcp_mounts",
}
_APP_OPTIONS: Mapping[type[Integration], str] = {
    DatabaseIntegration: "database",
    TelemetryIntegration: "telemetry",
    McpIntegration: "mcp",
    WebRTCIntegration: "webrtc",
}


def feature_contributions(
    *,
    owner: str,
    tables: Sequence[type | SqlTable],
    instrumentation: Sequence[type | TelemetryPart],
    mcp_mounts: Sequence[McpPart],
    integrations: Sequence[IntegrationPart],
) -> FeatureContributions:
    rows = sequence_items(tables, f"{owner} tables")
    ports = sequence_items(instrumentation, f"{owner} instrumentation")
    mounts = _mounts(mcp_mounts, f"{owner} mcp_mounts")
    custom = _custom_parts(integrations, f"{owner} integrations")
    parts: list[IntegrationPart] = []
    if rows:
        parts.append(DeclaredTables(rows))
    parts.extend(_instrumentation(ports, f"{owner} instrumentation"))
    parts.extend(mounts)
    _reject_repeated((*parts, *custom), owner)
    return FeatureContributions(
        tables=rows,
        instrumentation=ports,
        mcp_mounts=mounts,
        integrations=custom,
        _builtin_parts=tuple(parts),
    )


class AppSettings(TypedDict):
    database: DatabaseIntegration | None
    telemetry: TelemetryIntegration | None
    mcp: McpIntegration | None
    webrtc: WebRTCIntegration | None
    integrations: Sequence[Integration]


def app_services(
    settings: AppSettings, *, requested: Iterable[type[Integration]] = ()
) -> AppServices:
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
    custom = list(_custom_integrations(settings["integrations"]))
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
        database=cast("Database | None", configured.get("database")),
        telemetry=cast("Telemetry | None", configured.get("telemetry")),
        mcp=cast("Mcp | None", configured.get("mcp")),
        webrtc=cast("WebRTC | None", configured.get("webrtc")),
        integrations=tuple(custom),
        all_integrations=(*ordered, *custom),
    )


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
        return f"Pass integrations=[{kind.__name__}(...)] to Application."
    return f"Pass {option}= to Application."


def _mounts(values: Sequence[McpPart], name: str) -> tuple[McpPart, ...]:
    items = sequence_items(values, name, kind="McpMount")
    for index, item in enumerate(items):
        if not isinstance(item, McpPart):
            raise FeatureConfigurationError(
                f"{name}[{index}] expects a McpMount, got {type(item).__name__}. "
                "Pass Mcp to Application(mcp=...)."
            )
    return items


def _custom_parts(
    values: Sequence[IntegrationPart], name: str
) -> tuple[IntegrationPart, ...]:
    parts = sequence_items(values, name)
    for index, part in enumerate(parts):
        owner = getattr(type(part), "integration", None)
        if not isinstance(owner, type) or not issubclass(owner, Integration):
            raise FeatureConfigurationError(
                f"{name}[{index}] must be an integration part"
            )
        if integration_kind(owner) is WebRTCIntegration:
            raise FeatureConfigurationError(
                "Use @router.webrtc(path) to declare a session"
            )
        option = _FEATURE_OPTIONS.get(integration_kind(owner))
        if option is not None:
            raise FeatureConfigurationError(f"{name}[{index}] belongs in {option}=")
    return parts


def _custom_integrations(values: Sequence[Integration]) -> tuple[Integration, ...]:
    integrations = sequence_items(values, "integrations")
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


def sequence_items[ItemT](
    values: Sequence[ItemT], name: str, *, kind: str | None = None
) -> tuple[ItemT, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str | bytes):
        expected = f" of {kind} instances" if kind else ""
        raise FeatureConfigurationError(f"{name} must be a sequence{expected}")
    return tuple(values)


def unique_instances[ItemT](
    values: Sequence[object], expected_type: type[ItemT], parameter: str
) -> tuple[ItemT, ...]:
    result: list[ItemT] = []
    seen: set[int] = set()
    for index, value in enumerate(values):
        if not isinstance(value, expected_type):
            msg = f"{parameter}[{index}] must be a {expected_type.__name__} instance"
            raise FeatureConfigurationError(msg)
        if id(value) in seen:
            msg = f"{parameter}[{index}] duplicates an earlier instance"
            raise FeatureConfigurationError(msg)
        seen.add(id(value))
        result.append(value)
    return tuple(result)


def single_line_name(value: object, owner: str) -> str:
    if not is_single_line(value):
        raise FeatureConfigurationError(
            f"{owner} name must be a non-empty, single-line string"
        )
    return value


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
