from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Any

from dishka import DependencyKey, Scope
from fastapi import FastAPI
from fastapi.params import Depends
from pydantic import JsonValue

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.integration import IntegrationRoute, RouteContext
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


class OpenRpcExporter:
    kind = "openrpc"

    def export(
        self, app: FastAPI, routes: Sequence[tuple[str, Any]], *, base_url: str
    ) -> dict[str, JsonValue] | None:
        from .schema import export_websocket_contract

        return export_websocket_contract(
            app, base_url=base_url, registered_routes=routes
        )


OPENRPC = OpenRpcExporter()


class RegisteredRoute(IntegrationRoute):
    __slots__ = ("_roots", "operation_gates")

    def __init__(
        self,
        roots: Callable[[], DependencyRoots],
        operation_gates: Mapping[str, Sequence[Depends]],
    ) -> None:
        self._roots = roots
        self.operation_gates = operation_gates

    @property
    def contract(self) -> OpenRpcExporter:
        return OPENRPC

    def operations(self) -> tuple[str, ...]:
        try:
            return tuple(name for name, _ in self._roots())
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
                        feature_names=(context.feature,),
                        locations=(f"WEBSOCKET {context.path} ({method})", qualified),
                    )
                )
            context.record(CheckResult(name, "failed" if missing else "passed"))


def stream_dependencies(handler: object) -> tuple[tuple[str, tuple[type, ...]], ...]:
    endpoint = getattr(handler, ENDPOINT_ATTRIBUTE, None)
    if not isinstance(endpoint, MethodEndpoint):
        return ()
    try:
        streams = endpoint.protocol.subscriptions
    except Exception:  # noqa: BLE001 -- user handler signatures may fail inspection
        return ()
    return tuple(
        (
            stream.name,
            tuple(parameter.dependency for parameter in stream.injected_parameters),
        )
        for stream in streams
    )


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
