from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from .diagnostics import CheckIssue, CheckResult, MountInfo
from .errors import FeatureConfigurationError
from .service import Service

if TYPE_CHECKING:
    from dishka import AsyncContainer, DependencyKey, Provider, Scope
    from fastapi import APIRouter, FastAPI
    from fastapi.params import Depends
    from starlette.types import Lifespan


type Parts[PartT] = tuple[tuple[str, PartT], ...]


class Integration:
    __slots__ = ()
    auto_enable: ClassVar[bool] = False

    def providers(self, context: ProviderContext) -> Sequence[Provider]:
        return ()

    def final_providers(self, context: ProviderContext) -> Sequence[Provider]:
        return ()

    def prepare(self, context: IntegrationContext) -> Installer | None:
        return None

    def finalizer(self) -> Callable[[], None] | None:
        return None


class IntegrationPart(Protocol):
    """A feature-owned contribution to one integration."""

    integration: ClassVar[type[Integration]]


class BuiltinIntegration(Integration):
    __slots__ = ()


class DatabaseIntegration(BuiltinIntegration):
    __slots__ = ()


class TelemetryIntegration(BuiltinIntegration):
    __slots__ = ()


class McpIntegration(BuiltinIntegration):
    __slots__ = ()


class WebRtcIntegration(BuiltinIntegration):
    __slots__ = ()


class TelemetryPart:
    __slots__ = ()
    integration: ClassVar[type[Integration]] = TelemetryIntegration


class McpPart:
    __slots__ = ()
    integration: ClassVar[type[Integration]] = McpIntegration


class WebRtcPart:
    __slots__ = ()
    integration: ClassVar[type[Integration]] = WebRtcIntegration


class SqlTable(Protocol):
    """A SQLAlchemy ``Table`` declared by a feature."""

    @property
    def key(self) -> str:
        """Name of the table, qualified by its schema."""

    @property
    def metadata(self) -> Any:
        """SQLAlchemy metadata that owns the table."""


@dataclass(frozen=True, slots=True)
class DeclaredTables:
    integration: ClassVar[type[Integration]] = DatabaseIntegration
    models: tuple[type | SqlTable, ...]


@dataclass(frozen=True, slots=True)
class DeclaredPort(TelemetryPart):
    port: type[Any]


def integration_kind(integration: type[Integration]) -> type[Integration]:
    for kind in integration.__mro__:
        if BuiltinIntegration in kind.__bases__:
            return kind
    return integration


class DeclaredError(Protocol):
    """The parts of a declared error contract that integrations may read."""

    @property
    def status(self) -> int:
        """HTTP status code of the declared error."""

    @property
    def code(self) -> str:
        """Stable machine-readable error code."""


class ErrorLookup(Protocol):
    """Resolve an exception to the error contract the composition declares."""

    def resolve(self, exception: Exception) -> DeclaredError | None:
        """Return the declared error for the exception, or None."""


@dataclass(frozen=True, slots=True)
class ProviderContext:
    parts: Parts[Any]
    providers: tuple[Provider, ...]
    errors: ErrorLookup | None
    service: Service | None = None


@dataclass(frozen=True, slots=True)
class IntegrationContext:
    app: FastAPI
    parts: Parts[Any]
    routers: tuple[APIRouter, ...]
    container: AsyncContainer | None
    root_router: APIRouter | None = None
    service: Service | None = None
    available: Callable[[DependencyKey, Scope], bool] = lambda key, scope: False
    request_dependencies: Callable[[DependencyKey], Iterable[DependencyKey]] = (
        lambda key: ()
    )
    log: CheckLog = field(default_factory=lambda: CheckLog([], []))

    def report(self, issue: CheckIssue) -> None:
        self.log.report(issue)

    def record(self, result: CheckResult) -> None:
        self.log.record(result)


@dataclass(frozen=True, slots=True)
class Installer:
    install: Callable[[FastAPI, AsyncContainer | None], Lifespan[FastAPI] | None]
    before_routes: bool = False
    before_features: bool = False
    mounts: tuple[MountInfo, ...] = ()


class IntegrationError(FeatureConfigurationError):
    def __init__(self, code: str, message: str, hint: str) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


class ContractExporter(Protocol):
    """Export one contract document from the routes that carry this exporter."""

    @property
    def kind(self) -> str:
        """The stable document name, also used as its ``<kind>.json`` filename."""
        ...

    # smelt: ignore-next[typing/untyped-dict-return] -- public contract document
    def export(
        self, app: FastAPI, routes: Sequence[tuple[str, Any]], *, base_url: str
    ) -> dict[str, Any] | None:
        """Return the document for *routes*, or ``None`` when none apply."""
        ...


_ROUTE_ATTRIBUTE = "__canon_integration_route__"


class IntegrationRoute:
    __slots__ = ()

    @property
    def owner_feature(self) -> str | None:
        return None

    @property
    def contract(self) -> ContractExporter | None:
        return None

    def check(self, context: RouteContext) -> None:
        return None


class CheckLog:
    def __init__(self, issues: list[CheckIssue], results: list[CheckResult]) -> None:
        self.issues = issues
        self.results = results

    def report(self, issue: CheckIssue) -> None:
        self.issues.append(issue)

    def record(self, result: CheckResult) -> None:
        self.results.append(result)


class RouteContext:
    def __init__(
        self,
        *,
        feature: str,
        path: str,
        container: AsyncContainer | None,
        external_container: bool,
        available: Callable[[DependencyKey, Scope], bool],
        log: CheckLog,
        dependencies: Sequence[Depends] = (),
        integration: Integration | None = None,
    ) -> None:
        self.feature = feature
        self.path = path
        self.container = container
        self.external_container = external_container
        self.available = available
        self.dependencies = dependencies
        self.integration = integration
        self._log = log

    def report(self, issue: CheckIssue) -> None:
        self._log.report(issue)

    def record(self, result: CheckResult) -> None:
        self._log.record(result)


def attach_route(endpoint: Callable[..., Any], route: IntegrationRoute) -> None:
    if not isinstance(route, IntegrationRoute):
        raise TypeError("route must be an IntegrationRoute")
    endpoint.__dict__[_ROUTE_ATTRIBUTE] = route


def attached_route(endpoint: object) -> IntegrationRoute | None:
    route = getattr(endpoint, _ROUTE_ATTRIBUTE, None)
    return route if isinstance(route, IntegrationRoute) else None
