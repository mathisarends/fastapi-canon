from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Unpack

from fastapi_canon.error import AnyError
from fastapi_canon.error.contributions import RegistryContributions
from fastapi_canon.routing import GateStep, HttpRouter
from fastapi_canon.websockets.groups import (
    OperationGroup,
    adopt_snapshots,
    binary_stream,
    combine_snapshots,
    declare_socket,
    endpoint_path_variables,
    join_wire_name,
)
from fastapi_canon.websockets.mounting import websocket_path_model
from fastapi_canon.websockets.options import SocketDeclaration
from fastapi_canon.websockets.websocket import WebSocket

from .registration import RouterMount, mount_endpoint


@dataclass(frozen=True, slots=True)
class RouterOperations:
    group: OperationGroup
    gates: tuple[GateStep, ...]
    raises: tuple[AnyError, ...]
    default: tuple[GateStep, ...] = ()
    namespace: str = ""

    @property
    def names(self) -> tuple[str, ...]:
        names = (
            *(route.name for route in self.group.routes),
            *(stream.name for stream in self.group.streams),
        )
        return tuple(join_wire_name(self.namespace, name) for name in names)


def mount_websocket(
    router: HttpRouter, endpoint: WebSocket, operations: Sequence[RouterOperations]
) -> RegistryContributions:
    path = endpoint.path
    variables = endpoint_path_variables(router.prefix + path)
    snapshots = [
        entry.group.snapshot(
            raises=(*endpoint.raises, *entry.raises),
            gates=entry.gates,
            connection_variables=variables,
            default=entry.default,
            namespace=entry.namespace,
        )
        for entry in operations
    ]
    if endpoint.session:
        session, *members = snapshots
        adopt_snapshots(session, members)
        snapshots = [session]
    snapshot = combine_snapshots(snapshots, raises=endpoint.raises)
    protocol = snapshot.freeze()
    mount = RouterMount.declare(
        router,
        path,
        requires=endpoint.requires,
        raises=endpoint.raises,
        name=endpoint.name,
        subprotocol=endpoint.subprotocol,
        version=endpoint.version,
        middleware=endpoint.middleware,
        limits=endpoint.limits,
    )
    mounted = mount.definition().socket(
        router.prefix + path,
        groups=[snapshot],
        name=mount.endpoint_name(router.prefix),
        path_model=websocket_path_model(protocol),
        subprotocol=mount.subprotocol,
        summary=endpoint.summary,
    )
    return mount_endpoint(
        router,
        replace(mounted, declaration=endpoint),
        mount,
        source_groups=tuple((entry.group, entry.namespace) for entry in operations),
    )


def mount_stream(
    router: HttpRouter,
    mount: RouterMount,
    stream: Callable[..., Any],
    *,
    name: str | None,
    media_type: str | None,
    input_media_type: str | None,
    summary: str | None,
) -> RegistryContributions:
    namespace = OperationGroup(router.declared_namespace or "")
    declare = binary_stream(
        namespace,
        name=name,
        media_type=media_type,
        input_media_type=input_media_type,
        summary=summary,
    )
    declare(stream)
    endpoint = mount.definition().stream(
        router.prefix + mount.path,
        stream,
        name=mount.endpoint_name(router.prefix),
        subprotocol=mount.subprotocol,
        raises=mount.raises,
    )
    return mount_endpoint(router, endpoint, mount)


def mount_socket(
    router: HttpRouter,
    mount: RouterMount,
    handler: Callable[..., Any],
    **declaration: Unpack[SocketDeclaration],
) -> RegistryContributions:
    group = OperationGroup(router.declared_namespace or "")
    declare_socket(group, handler, **declaration)
    endpoint = mount.definition().socket(
        router.prefix + mount.path,
        handler,
        name=mount.endpoint_name(router.prefix),
        subprotocol=mount.subprotocol,
        raises=mount.raises,
    )
    return mount_endpoint(router, endpoint, mount)
