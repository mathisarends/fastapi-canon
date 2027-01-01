import re
from dataclasses import replace
from typing import Any, NamedTuple

from pydantic import BaseModel, create_model
from pydantic.fields import FieldInfo
from starlette.routing import compile_path
from starlette.types import Scope

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import inherited_namespace
from fastapi_canon.traversal import matched_route

from .definition import ServiceDefinition
from .endpoints import (
    AnyEndpoint,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
    mounted_errors,
)
from .groups import endpoint_path_variables, join_wire_name
from .path_params import WebSocketPathParams, path_input_names
from .protocol import ServiceProtocol


def endpoint_name_for_path(path: str) -> str:
    value = re.sub(r"[{}]", "", path)
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")
    return f"websocket_{value}" if value else "websocket_root"


def mounted_endpoint(
    endpoint: AnyEndpoint,
    path: str,
    errors: tuple[AnyError, ...],
    *,
    namespace: str = "",
) -> AnyEndpoint:
    match endpoint:
        case StreamEndpoint(stream=stream) if namespace:
            name = join_wire_name(namespace, stream.name)
            endpoint = replace(endpoint, stream=replace(stream, name=name))
        case SocketEndpoint(socket=socket) if namespace:
            name = join_wire_name(namespace, socket.name)
            endpoint = replace(endpoint, socket=replace(socket, name=name))
        case _:
            pass
    if isinstance(endpoint, MethodEndpoint) and endpoint.path != path:
        _, template, _ = compile_path(path)
        variables = endpoint_path_variables(template)
        if variables != endpoint.path_variables:
            groups = tuple(
                group.snapshot(raises=(), connection_variables=variables)
                for group in endpoint.groups
            )
            service = ServiceDefinition(version=endpoint.service.stated_version)
            service.socket(template, groups=groups, name=endpoint.name)
            endpoint = replace(
                endpoint,
                groups=groups,
                service=service,
                path_variables=variables,
                path_model=websocket_path_model(service.freeze()),
            )
    return replace(endpoint, path=path, raises=errors)


class _Mount(NamedTuple):
    path: str
    errors: tuple[AnyError, ...]
    namespace: str


class LocateEndpoint:
    def __init__(self, endpoint: AnyEndpoint) -> None:
        self._declared = endpoint
        self._mounted: dict[_Mount, AnyEndpoint] = {}

    def __call__(self, scope: Scope) -> AnyEndpoint:
        route = matched_route(scope)
        template = getattr(route, "path_format", None) or self._declared.path
        errors = mounted_errors(self._declared, getattr(route, "dependencies", ()))
        namespace = inherited_namespace(getattr(route, "endpoint", None))
        if (
            template == self._declared.path
            and errors == self._declared.raises
            and not namespace
        ):
            return self._declared
        key = _Mount(template, errors, namespace)
        if key not in self._mounted:
            self._mounted[key] = mounted_endpoint(
                self._declared, template, errors, namespace=namespace
            )
        return self._mounted[key]


def websocket_path_model(protocol: ServiceProtocol) -> type[BaseModel] | None:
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
