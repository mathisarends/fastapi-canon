from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from itertools import chain
from typing import Any

from dishka import DependencyKey, Scope
from fastapi import FastAPI
from fastapi.params import Depends
from pydantic import JsonValue
from starlette.routing import BaseRoute

from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckResult,
    WebSocketInfo,
    qualified_name,
)
from fastapi_canon.error import AnyError
from fastapi_canon.integration import (
    EXTERNAL_CONTAINER,
    IntegrationRoute,
    RouteContext,
    attached_route,
)
from fastapi_canon.routing import (
    AccessDeclaration,
    AdmissionDependency,
    admission_services,
)
from fastapi_canon.traversal import iter_contract_routes

from .endpoints import (
    ENDPOINT_ATTRIBUTE,
    SOURCE_GROUP_ATTRIBUTE,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
    mounted_errors,
)
from .groups import OperationGroup
from .schema import export_websocket_contract

type DependencyRoots = Iterable[tuple[str, Sequence[Any]]]
type StreamDependencies = tuple[tuple[str, tuple[type, ...]], ...]


class OpenRpcExporter:
    kind = "openrpc"

    def export(
        self, app: FastAPI, routes: Sequence[tuple[str, Any]], *, base_url: str
    ) -> dict[str, JsonValue] | None:

        return export_websocket_contract(
            app, base_url=base_url, registered_routes=routes
        )

    def export_features(
        self,
        app: FastAPI,
        routes: Sequence[tuple[str, Any]],
        *,
        base_url: str,
        features: Collection[str],
    ) -> dict[str, JsonValue] | None:

        hidden: dict[str, frozenset[str]] = {}
        for path, route in routes:
            declared = attached_route(getattr(route, "endpoint", None))
            owners = getattr(declared, "operation_owners", {})
            hidden[path] = frozenset(
                name for name, owner in owners.items() if owner not in features
            )
        return export_websocket_contract(
            app, base_url=base_url, registered_routes=routes, hidden=hidden
        )


OPENRPC = OpenRpcExporter()


class RegisteredRoute(IntegrationRoute):
    __slots__ = (
        "_roots",
        "_streams",
        "calls",
        "handshake",
        "operation_errors",
        "operation_gates",
        "operation_owners",
    )

    def __init__(
        self,
        roots: Callable[[], DependencyRoots],
        operation_gates: Mapping[str, Sequence[Depends]],
        *,
        operation_errors: Mapping[str, tuple[AnyError, ...]],
        streams: Callable[[], StreamDependencies],
        handshake: AccessDeclaration | None = None,
        calls: tuple[AccessDeclaration, ...] = (),
    ) -> None:
        self.handshake = handshake
        self.calls = calls
        self._roots = roots
        self._streams = streams
        self.operation_gates = operation_gates
        self.operation_errors = operation_errors
        self.operation_owners: Mapping[str, str] = {}

    @property
    def contract(self) -> OpenRpcExporter:
        return OPENRPC

    def operations(self) -> tuple[str, ...]:
        try:
            return tuple(name for name, _ in self._roots())
        except Exception:  # noqa: BLE001 -- user handler signatures may fail inspection
            return ()

    def streams(self) -> StreamDependencies:
        try:
            return self._streams()
        except Exception:  # noqa: BLE001 -- user handler signatures may fail inspection
            return ()

    def provider_checks(self, feature: str, path: str) -> tuple[str, ...]:
        prefix = _provider_prefix(feature, path)
        return tuple(f"{prefix}:{method}" for method in self.operations())

    def check(self, context: RouteContext) -> None:
        prefix = _provider_prefix(context.feature, context.path)
        try:
            requirements = tuple(self._roots())
        except Exception as error:  # noqa: BLE001 -- user handler signatures may fail inspection
            context.report(
                CheckIssue(
                    "canon.providers.E002",
                    f"Dependencies at {context.path!r} could not be inspected "
                    f"({type(error).__name__})",
                    "Check the router operations and handler signatures.",
                    feature_names=(context.feature,),
                    locations=(f"WEBSOCKET {context.path}",),
                )
            )
            context.record(CheckResult(prefix, "incomplete"))
            return
        first = _admission_index(context.dependencies)
        early = admission_services(context.dependencies[:first], path=context.path)
        gates = admission_services(context.dependencies[first:], path=context.path)
        injected = bool(early or gates)
        closed = False
        if not context.external_container:
            missing_early = _missing(context, early, scope=Scope.SESSION)
            missing_gates = _missing(context, gates)
            closed = bool(missing_early or missing_gates)
            _report_unbound(
                context,
                missing_early,
                scopes="APP/SESSION",
                hint="Register the service at APP or SESSION scope, or move the "
                "dependency into a gate in requires=.",
            )
            _report_unbound(
                context,
                missing_gates,
                scopes="APP/SESSION/REQUEST",
                hint=_PROVIDER_HINT,
            )
        for method, dependencies in requirements:
            name = f"{prefix}:{method}"
            if (dependencies or injected) and context.external_container:
                context.record(CheckResult(name, "skipped", EXTERNAL_CONTAINER))
                continue
            missing = _missing(context, dependencies)
            for dependency in missing:
                qualified = qualified_name(dependency)
                context.report(
                    CheckIssue(
                        "canon.providers.E002",
                        f"WebSocket operation {method!r} injects {qualified} without "
                        "an APP/SESSION/REQUEST binding",
                        _PROVIDER_HINT,
                        feature_names=(
                            self.operation_owners.get(method, context.feature),
                        ),
                        locations=(f"WEBSOCKET {context.path} ({method})", qualified),
                    )
                )
            failed = closed or missing
            context.record(CheckResult(name, "failed" if failed else "passed"))


_PROVIDER_HINT = "Register the default-component service in a feature provider."


def _admission_index(dependencies: Sequence[Depends]) -> int:
    for index, dependency in enumerate(dependencies):
        if isinstance(dependency, AdmissionDependency):
            return index
    return len(dependencies)


def _missing(
    context: RouteContext, services: Sequence[Any], *, scope: Scope = Scope.REQUEST
) -> list[Any]:
    return [
        service
        for service in services
        if not context.available(DependencyKey(service, ""), scope)
    ]


def _report_unbound(
    context: RouteContext, services: Sequence[Any], *, scopes: str, hint: str
) -> None:
    for service in services:
        qualified = qualified_name(service)
        context.report(
            CheckIssue(
                "canon.providers.E002",
                f"WebSocket gate or dependency at {context.path!r} injects "
                f"{qualified} without an {scopes} binding",
                hint,
                feature_names=(context.feature,),
                locations=(f"WEBSOCKET {context.path}", qualified),
            )
        )


def _provider_prefix(feature: str, path: str) -> str:
    return f"providers.websocket:{feature}:{path}"


def inspect_websockets(routes: Sequence[BaseRoute]) -> tuple[WebSocketInfo, ...]:
    validate_close_reasons(routes)
    websockets: list[WebSocketInfo] = []
    for path, route in iter_contract_routes(routes):
        handler = getattr(route, "endpoint", None)
        endpoint = getattr(handler, ENDPOINT_ATTRIBUTE, None)
        match endpoint:
            case SocketEndpoint():
                websockets.append(WebSocketInfo(path, "socket"))
            case StreamEndpoint():
                websockets.append(WebSocketInfo(path, "binary_stream"))
            case MethodEndpoint(protocol=protocol):
                methods = sorted(method.name for method in protocol.methods)
                streams = sorted(item.name for item in protocol.subscriptions)
                sources = getattr(handler, SOURCE_GROUP_ATTRIBUTE, ())
                declared = set(chain.from_iterable(map(_method_names, sources)))
                late = sorted(declared.difference(methods))
                websockets.append(
                    WebSocketInfo(
                        path,
                        "connection",
                        methods=tuple(methods),
                        streams=tuple(streams),
                        methods_added_late=tuple(late),
                    )
                )
    return tuple(websockets)


def validate_close_reasons(routes: Sequence[BaseRoute]) -> None:
    for _, route in iter_contract_routes(routes):
        endpoint = getattr(getattr(route, "endpoint", None), ENDPOINT_ATTRIBUTE, None)
        if isinstance(endpoint, (SocketEndpoint, StreamEndpoint)):
            mounted_errors(endpoint, getattr(route, "dependencies", ()))


def _method_names(namespace: OperationGroup) -> Iterable[str]:
    for route in namespace.routes:
        yield route.name
    for child in namespace.children:
        yield from _method_names(child)
