from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Unpack

from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo

from fastapi_canon.error import AnyError
from fastapi_canon.error.contributions import RegistryContributions
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import Access, AccessDeclaration, GateStep, HttpRouter
from fastapi_canon.websockets.groups import (
    OperationGroup,
    adopt_snapshots,
    binary_stream,
    combine_snapshots,
    declare_socket,
)
from fastapi_canon.websockets.options import SocketDeclaration
from fastapi_canon.websockets.path_params import (
    WebSocketPathParams,
    path_input_names,
)
from fastapi_canon.websockets.protocol import ServiceProtocol
from fastapi_canon.websockets.websocket import WebSocket

from .registration import RouterMount, mount_endpoint


@dataclass(frozen=True, slots=True)
class RouterOperations:
    group: OperationGroup
    gates: tuple[GateStep, ...]
    raises: tuple[AnyError, ...]
    access: Access

    def calls(self) -> tuple[AccessDeclaration, ...]:
        return tuple(
            AccessDeclaration(call.name, call.source, self.access.then(call.access))
            for call in self.group.access
        )

    @property
    def names(self) -> tuple[str, ...]:
        return (
            *(route.name for route in self.group.routes),
            *(stream.name for stream in self.group.streams),
        )


def mount_websocket(
    router: HttpRouter, endpoint: WebSocket, operations: Sequence[RouterOperations]
) -> RegistryContributions:
    path = endpoint.path
    snapshots = [
        entry.group.snapshot(
            raises=(*endpoint.raises, *entry.raises), gates=entry.gates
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
        path_model=_websocket_path_model(protocol),
        subprotocol=mount.subprotocol,
        summary=endpoint.summary,
    )
    calls: list[AccessDeclaration] = []
    for entry in operations:
        calls.extend(entry.calls())
    return mount_endpoint(
        router,
        replace(mounted, declaration=endpoint),
        mount,
        source_groups=tuple(entry.group for entry in operations),
        calls=tuple(calls),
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
    namespace = OperationGroup(router.namespace or "")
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
    declare_socket(OperationGroup(router.namespace or ""), handler, **declaration)
    endpoint = mount.definition().socket(
        router.prefix + mount.path,
        handler,
        name=mount.endpoint_name(router.prefix),
        subprotocol=mount.subprotocol,
        raises=mount.raises,
    )
    return mount_endpoint(router, endpoint, mount)


def _websocket_path_model(protocol: ServiceProtocol) -> type[BaseModel] | None:
    fields: dict[str, FieldInfo] = {}
    owners: dict[str, str] = {}
    inputs: dict[str, tuple[FieldInfo, str]] = {}
    operations: list[tuple[str, type[BaseModel] | None]] = [
        *((method.name, method.path_model) for method in protocol.methods),
        *((stream.name, stream.path_model) for stream in protocol.subscriptions),
    ]
    for operation, path_model in operations:
        if path_model is None:
            continue
        for field_name, field in path_model.model_fields.items():
            previous = fields.setdefault(field_name, field)
            previous_alias = previous.validation_alias
            alias = field.validation_alias
            previous_input = field_name if previous_alias is None else previous_alias
            field_input = field_name if alias is None else alias
            if previous_input != field_input:
                first, second = sorted((owners[field_name], operation))
                msg = (
                    f"WebSocket operations {first} and {second} declare path parameter "
                    f"{field_name!r} with different input aliases"
                )
                raise ConfigurationError(msg)
            owners.setdefault(field_name, operation)
            for input_name in path_input_names(field_name, field):
                other, owner = inputs.setdefault(input_name, (field, operation))
                if other.annotation != field.annotation:
                    difference = "types"
                elif other.metadata != field.metadata:
                    difference = "constraints"
                else:
                    continue
                msg = (
                    f"WebSocket operations {owner} and {operation} declare path "
                    f"parameter {input_name!r} with different {difference}"
                )
                raise ConfigurationError(msg)
    if not fields:
        return None
    definitions: dict[str, Any] = {
        name: (field.annotation, field) for name, field in fields.items()
    }
    model: type[BaseModel] = create_model(
        "WebSocketPathParams", __base__=WebSocketPathParams, **definitions
    )
    return model
