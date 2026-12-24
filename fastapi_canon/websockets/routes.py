from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Any

from dishka import DependencyKey, Scope
from fastapi import FastAPI
from fastapi.params import Depends
from pydantic import JsonValue

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.integration import (
    IntegrationRoute,
    RouteContext,
    attached_route,
)
from fastapi_canon.traversal import iter_contract_routes

from .endpoints import (
    ENDPOINT_ATTRIBUTE,
    SOURCE_NAMESPACE_ATTRIBUTE,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
)
from .namespace import WebSocketNamespace

type DependencyRoots = Iterable[tuple[str, Sequence[Any] | None]]
type StreamDependencies = tuple[tuple[str, tuple[type, ...]], ...]


class OpenRpcExporter:
    kind = "openrpc"

    def export(
        self, app: FastAPI, routes: Sequence[tuple[str, Any]], *, base_url: str
    ) -> dict[str, JsonValue] | None:
        from .schema import export_websocket_contract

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
        from .schema import export_websocket_contract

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
    __slots__ = ("_roots", "_streams", "operation_gates", "operation_owners")

    def __init__(
        self,
        roots: Callable[[], DependencyRoots],
        operation_gates: Mapping[str, Sequence[Depends]],
        *,
        streams: Callable[[], StreamDependencies],
    ) -> None:
        self._roots = roots
        self._streams = streams
        self.operation_gates = operation_gates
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

    def check(self, context: RouteContext) -> None:
        prefix = f"websocket.method_dependencies:{context.feature}:{context.path}"
        try:
            requirements = tuple(self._roots())
        except Exception:  # noqa: BLE001 -- user handler signatures may fail inspection
            context.report(
                CheckIssue(
                    "canon.providers.E002",
                    f"Dependencies at {context.path!r} could not be inspected",
                    "Check the mounted namespace declarations and handler signatures.",
                    feature_names=(context.feature,),
                    locations=(f"WEBSOCKET {context.path}",),
                )
            )
            context.record(CheckResult(prefix, "incomplete"))
            return
        for method, dependencies in requirements:
            name = f"{prefix}:{method}"
            if dependencies is None or (dependencies and context.external_container):
                context.record(CheckResult(name, "skipped"))
                continue
            missing = [
                dependency
                for dependency in dependencies
                if not context.available(DependencyKey(dependency, ""), Scope.REQUEST)
            ]
            for dependency in missing:
                qualified = qualified_name(dependency)
                context.report(
                    CheckIssue(
                        "canon.providers.E002",
                        f"WebSocket method {method!r} injects {qualified} without an "
                        "APP/SESSION/REQUEST binding",
                        "Register the default-component service in a feature provider.",
                        feature_names=(
                            self.operation_owners.get(method, context.feature),
                        ),
                        locations=(f"WEBSOCKET {context.path} ({method})", qualified),
                    )
                )
            context.record(CheckResult(name, "failed" if missing else "passed"))


@dataclass(frozen=True, slots=True)
class MountInfo:
    path: str
    kind: str
    streams: tuple[str, ...] = ()
    methods: tuple[str, ...] = ()
    methods_added_after_mount: tuple[str, ...] = ()


def inspect_websocket_mounts(app: FastAPI) -> tuple[MountInfo, ...]:
    mounts: list[MountInfo] = []
    for path, route in iter_contract_routes(app.routes):
        handler = getattr(route, "endpoint", None)
        endpoint = getattr(handler, ENDPOINT_ATTRIBUTE, None)
        if isinstance(endpoint, SocketEndpoint):
            mounts.append(MountInfo(path, "socket"))
            continue
        if isinstance(endpoint, StreamEndpoint):
            mounts.append(MountInfo(path, "binary_stream"))
            continue
        if not isinstance(endpoint, MethodEndpoint):
            continue
        method_names = sorted(method.name for method in endpoint.protocol.methods)
        methods = tuple(method_names)
        sources = getattr(handler, SOURCE_NAMESPACE_ATTRIBUTE, ())
        current = set(chain.from_iterable(_method_names(source) for source in sources))
        added = tuple(sorted(current.difference(methods)))
        stream_names = sorted(item.name for item in endpoint.protocol.subscriptions)
        mounts.append(
            MountInfo(
                path,
                "namespace",
                streams=tuple(stream_names),
                methods=methods,
                methods_added_after_mount=added,
            )
        )
    return tuple(mounts)


def _method_names(namespace: WebSocketNamespace) -> Iterable[str]:
    for route in namespace.routes:
        yield route.name
    for child in namespace.children:
        yield from _method_names(child)
