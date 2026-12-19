from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from itertools import chain
from typing import Any

from fastapi import FastAPI

from fastapi_canon.error import AnyError, installed_catalog
from fastapi_canon.integrations.websockets.channel import request_name
from fastapi_canon.integrations.websockets.contract import (
    RpcContract,
    ServerVariable,
    ServerVariableName,
    contract_from_endpoints,
)
from fastapi_canon.integrations.websockets.definition import (
    DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
    ENDPOINT_ATTRIBUTE,
    RpcAnyEndpoint,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
    channel_name_for_path,
)
from fastapi_canon.integrations.websockets.documents import JsonObject
from fastapi_canon.integrations.websockets.errors import ProtocolDefinitionError
from fastapi_canon.integrations.websockets.protocol import (
    RpcMethodDefinition,
    RpcProtocol,
    RpcSocketDefinition,
    RpcStreamDefinition,
    RpcSubscriptionDefinition,
)
from fastapi_canon.routing.gates import AdmissionDependency
from fastapi_canon.routing.traversal import iter_contract_routes


def export_rpc_contract(
    app: FastAPI,
    *,
    base_url: str = "{baseUrl}",
    registered_routes: Sequence[tuple[str, Any]] | None = None,
) -> JsonObject | None:
    contract = application_rpc_contract(
        app, base_url=base_url, registered_routes=registered_routes
    )
    if contract is None:
        return None
    document = contract.to_openrpc()
    document["x-canon-application"] = True
    return document


def application_rpc_contract(
    app: FastAPI,
    *,
    base_url: str = "{baseUrl}",
    variables: Mapping[ServerVariableName, ServerVariable] | None = None,
    registered_routes: Sequence[tuple[str, Any]] | None = None,
) -> RpcContract | None:
    endpoints: list[RpcAnyEndpoint] = []
    paths: dict[str, str] = {}
    versions: set[int] = set()
    routes = (
        iter_contract_routes(app.routes)
        if registered_routes is None
        else registered_routes
    )
    mounted: list[tuple[RpcAnyEndpoint, bool]] = []
    handshakes: dict[str, tuple[AnyError, ...]] = {}
    for path, route in routes:
        handler = getattr(route, "endpoint", None)
        endpoint = getattr(handler, ENDPOINT_ATTRIBUTE, None)
        if endpoint is not None:
            default_name = getattr(handler, DEFAULT_ENDPOINT_NAME_ATTRIBUTE, False)
            mounted.append((replace(endpoint, path=path), default_name))
            errors: list[AnyError] = []
            for dependency in getattr(route, "dependencies", ()):
                if isinstance(dependency, AdmissionDependency):
                    errors.extend(dependency.errors)
            if errors:
                handshakes[path] = tuple(dict.fromkeys(errors))

    name_counts = Counter(endpoint.name for endpoint, _ in mounted)
    for endpoint, default_name in mounted:
        path = endpoint.path
        name = endpoint.name
        if default_name and name_counts[name] > 1:
            name = channel_name_for_path(path)
        if name in paths:
            raise ProtocolDefinitionError(
                f"Ambiguous RPC endpoint {name!r}: "
                f"{paths[name]!r} and {path!r}; use unique endpoint names"
            )
        paths[name] = path
        versions.add(endpoint.service.version)
        endpoints.append(
            replace(endpoint, name=name) if name != endpoint.name else endpoint
        )
    if not endpoints:
        return None
    if len(versions) != 1:
        raise ProtocolDefinitionError(
            "Mounted RPC endpoints use different protocol versions"
        )

    methods: list[RpcMethodDefinition] = []
    subscriptions: list[RpcSubscriptionDefinition] = []
    streams = []
    sockets = []
    for endpoint in sorted(endpoints, key=lambda item: item.name):
        match endpoint:
            case RpcEndpoint():
                for channel in endpoint.channels:
                    protocol = channel.freeze()
                    methods.extend(
                        replace(
                            item,
                            server=endpoint.name,
                            request_name=request_name(item.name),
                        )
                        for item in protocol.methods
                    )
                    subscriptions.extend(
                        replace(item, server=endpoint.name)
                        for item in protocol.subscriptions
                    )
            case RpcStreamEndpoint():
                streams.append(replace(endpoint.stream, server=endpoint.name))
            case RpcSocketEndpoint():
                sockets.append(replace(endpoint.socket, server=endpoint.name))
    names: set[str] = set()
    for operation in chain[
        RpcMethodDefinition
        | RpcSubscriptionDefinition
        | RpcStreamDefinition
        | RpcSocketDefinition
    ](methods, subscriptions, streams, sockets):
        if operation.name in names:
            raise ProtocolDefinitionError(
                f"Duplicate mounted RPC operation {operation.name!r}"
            )
        names.add(operation.name)
    for name in names:
        parts = name.split(".")
        if any(".".join(parts[:index]) in names for index in range(1, len(parts))):
            raise ProtocolDefinitionError(
                f"RPC operation {name!r} conflicts with a namespace"
            )
    protocol = RpcProtocol(
        methods=methods,
        subscriptions=subscriptions,
        streams=streams,
        sockets=sockets,
        version=versions.pop(),
    )
    contract = contract_from_endpoints(
        sorted(endpoints, key=lambda item: item.name),
        protocol,
        title=app.title,
        handshakes=handshakes,
        description=app.description,
        base_url=base_url,
        variables=variables,
    )
    return contract.with_error_catalog(installed_catalog(app))
