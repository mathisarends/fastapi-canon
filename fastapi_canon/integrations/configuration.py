from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    AppOptions,
    FeatureParts,
    Integration,
    IntegrationPart,
)

if TYPE_CHECKING:
    from sqlalchemy import Table

    from fastapi_canon.integrations.database import Database
    from fastapi_canon.integrations.mcp.contracts import McpIntegration, Mount
    from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
    from fastapi_canon.integrations.webrtc.declarations import Session, WebRTC


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureIntegrations(FeatureParts):
    tables: Sequence[type | Table] = ()
    instrumentation: Sequence[Instrumentation] = ()
    mcp: Sequence[Mount] = ()
    webrtc: Sequence[Session] = ()
    custom: Sequence[IntegrationPart] = ()
    parts: tuple[IntegrationPart, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        tables = _sequence(self.tables, "tables")
        object.__setattr__(self, "tables", tables)
        groups: list[IntegrationPart] = []
        if tables:
            from fastapi_canon.integrations.database.database import TableGroup

            groups.append(TableGroup(tables))
        for name in ("instrumentation", "mcp", "webrtc", "custom"):
            values = _sequence(getattr(self, name), name)
            object.__setattr__(self, name, values)
            groups.extend(values)
        _validate_parts(self, groups)
        object.__setattr__(self, "parts", tuple(groups))


@dataclass(frozen=True, slots=True, kw_only=True)
class AppIntegrations(AppOptions):
    database: Database | None = None
    telemetry: Telemetry | None = None
    mcp: McpIntegration | None = None
    webrtc: WebRTC | None = None
    custom: Sequence[Integration] = ()
    enabled: tuple[Integration, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        _validate_options(self)
        custom = _sequence(self.custom, "custom")
        object.__setattr__(self, "custom", custom)
        builtins = (self.database, self.telemetry, self.mcp, self.webrtc)
        configured = tuple(item for item in builtins if item is not None)
        enabled = (*configured, *custom)
        _validate_enabled(enabled)
        object.__setattr__(self, "enabled", enabled)


def _validate_enabled(enabled: tuple[Integration, ...]) -> None:
    seen: set[type[Integration]] = set()
    for item in enabled:
        if not isinstance(item, Integration):
            raise FeatureConfigurationError("custom must contain Integration instances")
        if type(item) in seen:
            raise FeatureConfigurationError(
                f"AppIntegrations enables {type(item).__name__} again"
            )
        seen.add(type(item))


def _sequence[T](values: Sequence[T], name: str) -> tuple[T, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str | bytes):
        raise FeatureConfigurationError(f"{name} must be a sequence")
    return tuple(values)


def _validate_parts(
    parts: FeatureIntegrations, groups: Sequence[IntegrationPart]
) -> None:
    identities = {id(part) for part in groups}
    if len(identities) != len(groups):
        raise FeatureConfigurationError(
            "FeatureIntegrations duplicates an earlier instance"
        )
    if parts.instrumentation:
        from fastapi_canon.integrations.opentelemetry import Instrumentation

        _validate_entries(parts.instrumentation, Instrumentation, "instrumentation")
    if parts.mcp:
        from fastapi_canon.integrations.mcp.contracts import Mount

        _validate_entries(parts.mcp, Mount, "mcp", expected="McpMount")
    if parts.webrtc:
        from fastapi_canon.integrations.webrtc.declarations import Session

        _validate_entries(parts.webrtc, Session, "webrtc")
    for index, value in enumerate(parts.custom):
        owner = getattr(type(value), "integration", None)
        if not isinstance(owner, type) or not issubclass(owner, Integration):
            raise FeatureConfigurationError(
                f"custom[{index}] must be an integration part"
            )


def _validate_entries(
    values: Sequence[object], kind: type, name: str, *, expected: str | None = None
) -> None:
    label = kind.__name__ if expected is None else expected
    for index, value in enumerate(values):
        if not isinstance(value, kind):
            raise FeatureConfigurationError(
                f"{name}[{index}] must be a {label} instance"
            )


def _validate_options(options: AppIntegrations) -> None:
    if options.database is not None:
        from fastapi_canon.integrations.database import Database

        _require_option(options.database, Database, "database")
    if options.telemetry is not None:
        from fastapi_canon.integrations.opentelemetry import Telemetry

        _require_option(options.telemetry, Telemetry, "telemetry")
    if options.mcp is not None:
        from fastapi_canon.integrations.mcp.contracts import McpIntegration

        if not isinstance(options.mcp, McpIntegration):
            raise FeatureConfigurationError("mcp must be a Mcp instance")
    if options.webrtc is not None:
        from fastapi_canon.integrations.webrtc import WebRTC

        _require_option(options.webrtc, WebRTC, "webrtc")


def _require_option(value: object, kind: type, name: str) -> None:
    if not isinstance(value, kind):
        raise FeatureConfigurationError(f"{name} must be a {kind.__name__} instance")
