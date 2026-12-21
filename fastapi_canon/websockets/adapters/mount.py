from collections.abc import Sequence
from typing import Any

from fastapi.params import Depends
from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo
from starlette.routing import WebSocketRoute

from fastapi_canon.error.contributions import RegistryContributions
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.gates import admission_requirements
from fastapi_canon.routing.http import CanonRouter
from fastapi_canon.websockets.adapters.fastapi import CanonWebSocketRouter
from fastapi_canon.websockets.definition import (
    DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
    SOURCE_NAMESPACE_ATTRIBUTE,
    endpoint_name_for_path,
)
from fastapi_canon.websockets.namespace import WebSocket, WebSocketNamespace
from fastapi_canon.websockets.protocol import (
    RpcProtocol,
    WebSocketPathParams,
    path_input_names,
)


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
    adapter.socket(
        path,
        namespaces=[snapshot],
        name=endpoint.name
        if endpoint.name is not None
        else endpoint_name_for_path(router.prefix + path),
        path_model=_websocket_path_model(protocol),
        subprotocol=endpoint.subprotocol,
        summary=endpoint.summary,
    )
    return mount_adapter(
        router,
        adapter,
        path=path,
        dependencies=endpoint.dependencies,
        gates=gates.dependencies,
        default_name=endpoint.name is None,
        source_namespaces=endpoint.namespaces,
    )


def mount_adapter(
    router: CanonRouter,
    adapter: CanonWebSocketRouter,
    *,
    path: str,
    dependencies: Sequence[Depends],
    gates: Sequence[Depends],
    default_name: bool,
    source_namespaces: tuple[WebSocketNamespace, ...] = (),
) -> RegistryContributions:
    adapter.freeze()
    route = adapter.routes[0]
    if not isinstance(route, WebSocketRoute) or not hasattr(route, "dependencies"):
        raise ConfigurationError("The namespace adapter did not produce a WebSocket")
    if default_name:
        route.endpoint.__dict__[DEFAULT_ENDPOINT_NAME_ATTRIBUTE] = True
    if source_namespaces:
        route.endpoint.__dict__[SOURCE_NAMESPACE_ATTRIBUTE] = source_namespaces
    router.add_api_websocket_route(
        path,
        route.endpoint,
        name=route.name,
        dependencies=[*route.dependencies, *gates, *dependencies]
        if gates
        else [*dependencies, *route.dependencies],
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
