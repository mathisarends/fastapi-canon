from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, runtime_checkable

from dishka import DependencyKey, Scope

from .diagnostics import (
    CheckIssue,
    CheckResult,
    McpEndpointInfo,
    McpOperationInfo,
    OperationInfo,
)
from .errors import ConfigurationError
from .service import Service

if TYPE_CHECKING:
    from dishka import AsyncContainer, Provider
    from dishka.dependency_source import Factory
    from fastapi import APIRouter, FastAPI
    from fastapi.params import Depends
    from starlette.types import Lifespan


EXTERNAL_CONTAINER = (
    "The app has its own Dishka container. Canon checks only the providers of features."
)

type Parts[PartT] = tuple[tuple[str, PartT], ...]


class Integration:
    __slots__ = ()
    auto_enable: ClassVar[bool] = False

    def providers(
        self,
        context: ProviderContext,  # noqa: ARG002 -- integrations override this hook
    ) -> Sequence[Provider]:
        return ()

    def final_providers(
        self,
        context: ProviderContext,  # noqa: ARG002 -- integrations override this hook
    ) -> Sequence[Provider]:
        return ()

    def prepare(
        self,
        context: IntegrationContext,  # noqa: ARG002 -- integrations override this hook
    ) -> Installer | None:
        return None

    def check_route(self, route: IntegrationRoute, context: RouteContext) -> None:
        pass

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

    def uninstrumented_ports(
        self,
        parts: Parts[Any],  # noqa: ARG002 -- integrations override this hook
        providers: Parts[Provider],  # noqa: ARG002 -- integrations override this hook
    ) -> Parts[type[Any]] | None:
        return None


@dataclass(frozen=True, slots=True)
class OperationTracing:
    start: Callable[[str, str | None, object | None], Callable[[str], None] | None]

    @classmethod
    def available(cls, container: AsyncContainer | None) -> bool:
        return (
            dependency_factory(container, DependencyKey(cls, ""), Scope.APP) is not None
        )

    @classmethod
    async def resolve(cls, container: AsyncContainer | None) -> OperationTracing | None:
        if container is None or not cls.available(container):
            return None
        return await container.get(cls)


class JobTracing(OperationTracing):
    __slots__ = ()


class McpTracing(OperationTracing):
    __slots__ = ()


class McpIntegration(BuiltinIntegration):
    __slots__ = ()


class WebRTCIntegration(BuiltinIntegration):
    __slots__ = ()


class TelemetryPart:
    __slots__ = ()
    integration: ClassVar[type[Integration]] = TelemetryIntegration


class McpPart:
    __slots__ = ()
    integration: ClassVar[type[Integration]] = McpIntegration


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
    available: Callable[[DependencyKey, Scope], bool] = field(kw_only=True)
    log: CheckLog = field(kw_only=True)
    feature_routers: Parts[APIRouter] = field(default=(), kw_only=True)

    def report(self, issue: CheckIssue) -> None:
        self.log.report(issue)

    def record(self, result: CheckResult) -> None:
        self.log.record(result)


@dataclass(frozen=True, slots=True)
class Installer:
    install: Callable[[FastAPI, AsyncContainer | None], Lifespan[FastAPI] | None]
    before_routes: bool = False
    before_features: bool = False
    mcp_endpoints: tuple[McpEndpointInfo, ...] = ()
    mcp_operations: tuple[McpOperationInfo, ...] = ()
    websocket_operations: tuple[OperationInfo, ...] = ()


class IntegrationError(ConfigurationError):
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


@runtime_checkable
class FeatureContractExporter(Protocol):
    """Export routes that several features share for a selection of them."""

    # smelt: ignore-next[typing/untyped-dict-return] -- public contract document
    def export_features(
        self,
        app: FastAPI,
        routes: Sequence[tuple[str, Any]],
        *,
        base_url: str,
        features: Collection[str],
    ) -> dict[str, Any] | None:
        """Return the document for the operations that *features* declare."""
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

    def provider_checks(
        self,
        feature: str,  # noqa: ARG002 -- integrations override this hook
        path: str,  # noqa: ARG002 -- integrations override this hook
    ) -> tuple[str, ...]:
        return ()

    def check(self, context: RouteContext) -> None:
        pass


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

    def request_dependencies(self, key: DependencyKey) -> Iterator[DependencyKey]:
        pending = [key]
        seen: set[DependencyKey] = set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            factory = dependency_factory(self.container, current, Scope.REQUEST)
            if factory is None or factory.scope is not Scope.REQUEST:
                continue
            yield factory.provides
            pending.extend(factory.dependencies)
            pending.extend(factory.kw_dependencies.values())

    def report(self, issue: CheckIssue) -> None:
        self._log.report(issue)

    def record(self, result: CheckResult) -> None:
        self._log.record(result)


class _ServiceSession:
    def __init__(self, app: AsyncContainer, session: AsyncContainer) -> None:
        self._app = app
        self._session: AsyncContainer | None = session

    def parent(self, app: AsyncContainer) -> AsyncContainer:
        if self._app is app and self._session is not None:
            return self._session
        return app

    def close(self) -> None:
        self._session = None


_active_session: ContextVar[_ServiceSession | None] = ContextVar(
    "canon.service_session", default=None
)


_session_resolutions: ContextVar[tuple[object, ...]] = ContextVar(
    "canon.session_resolutions", default=()
)


class SessionLock:
    def __init__(self) -> None:
        self._active: set[object] = set()
        self._released = asyncio.Event()

    async def __aenter__(self) -> None:
        enclosing = _session_resolutions.get()
        while not self._active.issubset(enclosing):
            await self._released.wait()
        resolution = object()
        self._active.add(resolution)
        _session_resolutions.set((*enclosing, resolution))

    async def __aexit__(self, *_: object) -> None:
        *enclosing, resolution = _session_resolutions.get()
        _session_resolutions.set(tuple(enclosing))
        self._active.remove(resolution)
        self._released.set()
        self._released = asyncio.Event()


@contextmanager
def bind_service_session(
    app: AsyncContainer, session: AsyncContainer
) -> Iterator[None]:
    binding = _ServiceSession(app, session)
    token = _active_session.set(binding)
    try:
        yield
    finally:
        binding.close()
        _active_session.reset(token)


def request_parent(app: AsyncContainer) -> AsyncContainer:
    current = _active_session.get()
    return app if current is None else current.parent(app)


def dependency_factory(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> Factory | None:
    if container is None:
        return None
    parent: AsyncContainer | None = container
    while parent is not None:
        if (factory := parent.registry.get_factory(key)) is not None:
            return factory
        parent = parent.parent_container
    if container.scope is through_scope:
        return None
    registry = container.registry.child_registry
    while registry is not None:
        if (factory := registry.get_factory(key)) is not None:
            return factory
        if registry.scope is through_scope:
            break
        registry = registry.child_registry
    return None


def attach_route(endpoint: Callable[..., Any], route: IntegrationRoute) -> None:
    if not isinstance(route, IntegrationRoute):
        raise TypeError("route must be an IntegrationRoute")
    endpoint.__dict__[_ROUTE_ATTRIBUTE] = route


def attached_route(endpoint: object) -> IntegrationRoute | None:
    route = getattr(endpoint, _ROUTE_ATTRIBUTE, None)
    return route if isinstance(route, IntegrationRoute) else None
