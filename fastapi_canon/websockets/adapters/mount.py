from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Unpack

from fastapi.params import Depends
from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo
from starlette.routing import WebSocketRoute

from fastapi_canon.error.contributions import RegistryContributions
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import (
    CanonRouter,
    admission_requirements,
)
from fastapi_canon.websockets.definition import endpoint_name_for_path
from fastapi_canon.websockets.endpoints import (
    DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
    SOURCE_NAMESPACE_ATTRIBUTE,
)
from fastapi_canon.websockets.namespace import (
    WebSocket,
    WebSocketNamespace,
    declare_socket,
)
from fastapi_canon.websockets.options import SocketDeclaration
from fastapi_canon.websockets.path_params import (
    WebSocketPathParams,
    path_input_names,
)
from fastapi_canon.websockets.protocol import RpcProtocol

from .fastapi import CanonWebSocketRouter


@dataclass(frozen=True, slots=True, kw_only=True)
class RouterMount:
    path: str
    name: str | None
    dependencies: Sequence[Depends]
    gates: Sequence[Depends]
    subprotocol: str | None

    def endpoint_name(self, prefix: str) -> str:
        if self.name is not None:
            return self.name
        return endpoint_name_for_path(prefix + self.path)


def mount_websocket(router: CanonRouter, endpoint: WebSocket) -> RegistryContributions:
    if not isinstance(endpoint, WebSocket):
        raise ConfigurationError("include_websocket expects a WebSocket")
    path = endpoint.path
    snapshot = WebSocketNamespace()
    for namespace in endpoint.namespaces:
        snapshot.include_namespace(namespace)
    protocol = snapshot.freeze()
    if protocol.streams or protocol.sockets:
        raise ConfigurationError(
            "WebSocket accepts JSON-RPC methods and message streams; "
            "declare binary streams with @router.stream and sockets with @router.socket"
        )
    gates = admission_requirements(
        endpoint.requires, path=router.prefix + path, inherited=router.raises
    )
    adapter = CanonWebSocketRouter(
        prefix=router.prefix,
        version=endpoint.version,
        context=endpoint.context,
        rejects=(*endpoint.rejects, *gates.raises),
        rejections=endpoint.rejections,
        middleware=endpoint.middleware,
        limits=endpoint.limits,
        drain=endpoint.drain,
    )
    mount = RouterMount(
        path=path,
        name=endpoint.name,
        dependencies=endpoint.dependencies,
        gates=gates.dependencies,
        subprotocol=endpoint.subprotocol,
    )
    adapter.socket(
        path,
        namespaces=[snapshot],
        name=mount.endpoint_name(router.prefix),
        path_model=_websocket_path_model(protocol),
        subprotocol=mount.subprotocol,
        summary=endpoint.summary,
    )
    return _mount_adapter(router, adapter, mount, source_namespaces=endpoint.namespaces)


def mount_stream(
    router: CanonRouter,
    adapter: CanonWebSocketRouter,
    mount: RouterMount,
    *,
    stream: Callable[..., Any],
    content_type: str | None,
    input_content_type: str | None,
    summary: str | None,
) -> RegistryContributions:
    namespace = WebSocketNamespace(router.namespace or "")
    declare: Any = namespace.stream(
        content_type=content_type,
        input_content_type=input_content_type,
        summary=summary,
    )
    declare(stream)
    adapter.stream(
        mount.path,
        stream,
        name=mount.endpoint_name(router.prefix),
        subprotocol=mount.subprotocol,
    )
    return _mount_adapter(router, adapter, mount)


def mount_socket(
    router: CanonRouter,
    adapter: CanonWebSocketRouter,
    mount: RouterMount,
    *,
    handler: Callable[..., Any],
    **declaration: Unpack[SocketDeclaration],
) -> RegistryContributions:
    declare_socket(WebSocketNamespace(router.namespace or ""), handler, **declaration)
    adapter.socket(
        mount.path,
        handler,
        name=mount.endpoint_name(router.prefix),
        subprotocol=mount.subprotocol,
    )
    return _mount_adapter(router, adapter, mount)


def _mount_adapter(
    router: CanonRouter,
    adapter: CanonWebSocketRouter,
    mount: RouterMount,
    *,
    source_namespaces: tuple[WebSocketNamespace, ...] = (),
) -> RegistryContributions:
    adapter.freeze()
    route = adapter.routes[0]
    if not isinstance(route, WebSocketRoute) or not hasattr(route, "dependencies"):
        raise ConfigurationError("The namespace adapter did not produce a WebSocket")
    if mount.name is None:
        route.endpoint.__dict__[DEFAULT_ENDPOINT_NAME_ATTRIBUTE] = True
    if source_namespaces:
        route.endpoint.__dict__[SOURCE_NAMESPACE_ATTRIBUTE] = source_namespaces
    router.add_api_websocket_route(
        mount.path,
        route.endpoint,
        name=route.name,
        dependencies=[*route.dependencies, *mount.gates, *mount.dependencies]
        if mount.gates
        else [*mount.dependencies, *route.dependencies],
    )
    return adapter.error_registries


def _websocket_path_model(protocol: RpcProtocol) -> type[BaseModel] | None:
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
                    f"RPC operations {first} and {second} declare path parameter "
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
                    f"RPC operations {owner} and {operation} declare path "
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
