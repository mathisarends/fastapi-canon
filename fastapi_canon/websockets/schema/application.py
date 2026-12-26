from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from itertools import chain
from types import MappingProxyType
from typing import Any

from fastapi import FastAPI

from fastapi_canon.error import AnyError, installed_catalog
from fastapi_canon.routing import (
    AdmissionDependency,
)
from fastapi_canon.traversal import (
    iter_contract_routes,
    iter_path_types,
    query_inputs,
)
from fastapi_canon.websockets.contract import (
    WebSocketContract,
    contract_from_endpoints,
)
from fastapi_canon.websockets.definition import endpoint_name_for_path
from fastapi_canon.websockets.documents import JsonObject, QueryDocument
from fastapi_canon.websockets.endpoints import (
    DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
    ENDPOINT_ATTRIBUTE,
    AnyEndpoint,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
    contract_version,
    mounted_errors,
)
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.groups import request_name
from fastapi_canon.websockets.protocol import (
    MethodDefinition,
    ServiceProtocol,
    SocketDefinition,
    StreamDefinition,
    SubscriptionDefinition,
)


def export_websocket_contract(
    app: FastAPI,
    *,
    base_url: str = "{baseUrl}",
    registered_routes: Sequence[tuple[str, Any]] | None = None,
    hidden: Mapping[str, Collection[str]] = MappingProxyType({}),
) -> JsonObject | None:
    contract = application_websocket_contract(
        app, base_url=base_url, registered_routes=registered_routes, hidden=hidden
    )
    if contract is None:
        return None
    document = contract.to_openrpc()
    document["x-canon-application"] = True
    return document


def application_websocket_contract(  # noqa: C901, PLR0912, PLR0915 -- adds each contract part in order
    app: FastAPI,
    *,
    base_url: str = "{baseUrl}",
    registered_routes: Sequence[tuple[str, Any]] | None = None,
    hidden: Mapping[str, Collection[str]] = MappingProxyType({}),
) -> WebSocketContract | None:
    endpoints: list[AnyEndpoint] = []
    paths: dict[str, str] = {}
    routes = (
        iter_contract_routes(app.routes)
        if registered_routes is None
        else registered_routes
    )
    mounted: list[tuple[AnyEndpoint, bool]] = []
    handshakes: dict[str, tuple[AnyError, ...]] = {}
    types: dict[str, dict[str, Any]] = {}
    queries: dict[str, dict[str, QueryDocument]] = {}
    for path, route in routes:
        handler = getattr(route, "endpoint", None)
        endpoint = getattr(handler, ENDPOINT_ATTRIBUTE, None)
        if endpoint is not None:
            default_name = getattr(handler, DEFAULT_ENDPOINT_NAME_ATTRIBUTE, False)
            dependencies = getattr(route, "dependencies", ())
            errors_for_mount = mounted_errors(endpoint, dependencies)
            mounted.append(
                (replace(endpoint, path=path, raises=errors_for_mount), default_name)
            )
            errors: list[AnyError] = []
            for dependency in dependencies:
                if isinstance(dependency, AdmissionDependency):
                    errors.extend(dependency.errors)
            if errors:
                handshakes[path] = tuple(dict.fromkeys(errors))
            dependant = getattr(route, "dependant", None)
            if dependant is not None:
                types[path] = dict(iter_path_types(dependant))
                queries[path] = {}
                for name, item in query_inputs(dependant).items():
                    types[path][name] = item.annotation
                    default = {k: v for k, v in item.schema.items() if k == "default"}
                    queries[path][name] = {
                        "schema": default,
                        "required": item.required,
                    }

    name_counts = Counter(endpoint.name for endpoint, _ in mounted)
    for endpoint, default_name in mounted:
        path = endpoint.path
        name = endpoint.name
        if default_name and name_counts[name] > 1:
            name = endpoint_name_for_path(path)
        if name in paths:
            raise ProtocolDefinitionError(
                f"Ambiguous WebSocket connection {name!r}: "
                f"{paths[name]!r} and {path!r}; use unique connection names"
            )
        paths[name] = path
        endpoints.append(
            replace(endpoint, name=name) if name != endpoint.name else endpoint
        )
    if not endpoints:
        return None
    version = contract_version(app, endpoints)

    methods: list[MethodDefinition] = []
    subscriptions: list[SubscriptionDefinition] = []
    streams = []
    sockets = []
    for endpoint in sorted(endpoints, key=lambda item: item.name):
        match endpoint:
            case MethodEndpoint():
                skipped = hidden.get(endpoint.path, ())
                for namespace in endpoint.groups:
                    protocol = namespace.freeze()
                    methods.extend(
                        replace(
                            item,
                            connection=endpoint.name,
                            request_name=request_name(item.name),
                            raises=endpoint.errors_for(item.raises),
                        )
                        for item in protocol.methods
                        if item.name not in skipped
                    )
                    subscriptions.extend(
                        replace(
                            item,
                            connection=endpoint.name,
                            raises=endpoint.errors_for(item.raises),
                        )
                        for item in protocol.subscriptions
                        if item.name not in skipped
                    )
            case StreamEndpoint():
                streams.append(replace(endpoint.stream, connection=endpoint.name))
            case SocketEndpoint():
                sockets.append(replace(endpoint.socket, connection=endpoint.name))
    names: set[str] = set()
    for operation in chain[
        MethodDefinition | SubscriptionDefinition | StreamDefinition | SocketDefinition
    ](methods, subscriptions, streams, sockets):
        if operation.name in names:
            raise ProtocolDefinitionError(
                f"Duplicate WebSocket operation {operation.name!r}"
            )
        names.add(operation.name)
    for name in names:
        parts = name.split(".")
        if any(".".join(parts[:index]) in names for index in range(1, len(parts))):
            raise ProtocolDefinitionError(
                f"WebSocket operation {name!r} conflicts with a namespace"
            )
    protocol = ServiceProtocol(
        methods=methods,
        subscriptions=subscriptions,
        streams=streams,
        sockets=sockets,
        version=version,
    )
    return contract_from_endpoints(
        sorted(endpoints, key=lambda item: item.name),
        protocol,
        title=app.title,
        handshakes=handshakes,
        query=queries,
        declared_types=types,
        description=app.description,
        base_url=base_url,
        registry=installed_catalog(app),
    )
