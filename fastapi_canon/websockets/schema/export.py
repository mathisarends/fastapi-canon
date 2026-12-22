import importlib
from collections.abc import Mapping
from dataclasses import replace

from fastapi import FastAPI

from fastapi_canon.errors import CanonError
from fastapi_canon.websockets.contract import (
    RpcContract,
    ServerVariable,
    ServerVariableName,
)
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.namespace import WebSocket, WebSocketNamespace
from fastapi_canon.websockets.openrpc import Server
from fastapi_canon.websockets.protocol import RpcProtocol


class ProtocolReferenceError(CanonError):
    pass


def load_protocol(
    reference: str,
) -> RpcProtocol:
    source = load_contract_source(reference)
    return source.protocol


def load_contract_source(
    reference: str,
    *,
    base_url: str | None = None,
    variables: Mapping[ServerVariableName, ServerVariable] | None = None,
) -> RpcContract:
    module_name, separator, attribute_name = reference.partition(":")
    if not separator or not module_name or not attribute_name:
        raise ProtocolReferenceError(
            f"Expected a module:attribute reference, got {reference!r}"
        )
    try:
        module = importlib.import_module(module_name)
    except ImportError as error:
        raise ProtocolReferenceError(f"Cannot import {module_name}: {error}") from error
    try:
        source = getattr(module, attribute_name)
    except AttributeError as error:
        raise ProtocolReferenceError(
            f"{module_name} has no attribute {attribute_name}"
        ) from error
    match source:
        case FastAPI():
            from .application import (
                application_rpc_contract,
            )

            contract = application_rpc_contract(
                source,
                base_url="{baseUrl}" if base_url is None else base_url,
                variables=variables,
            )
            if contract is None:
                raise ProtocolReferenceError(f"{reference} mounts no RPC endpoints")
            return contract
        case _ if base_url is not None or variables is not None:
            raise ProtocolReferenceError(
                "base_url and variables apply only to FastAPI application sources"
            )
        case RpcDefinition():
            raise ProtocolReferenceError(
                f"{reference} is an RpcDefinition; reference the FastAPI application "
                "that mounts it instead"
            )
        case WebSocketNamespace() | WebSocket():
            raise ProtocolReferenceError(
                f"{reference} is a {type(source).__name__}. Reference the FastAPI "
                "application that mounts the endpoint"
            )
        case RpcContract():
            return source
        case _:
            raise ProtocolReferenceError(
                f"{reference} is a {type(source).__name__}, not an RpcContract"
            )


def render_contract(
    source: RpcContract,
    *,
    title: str | None = None,
    description: str | None = None,
    servers: tuple[Server, ...] | None = None,
) -> str:
    resolved_title = source.title if title is None else title
    resolved_description = source.description if description is None else description
    resolved_servers = tuple(source.servers) if servers is None else servers
    return replace(
        source,
        title=resolved_title,
        description=resolved_description,
        servers=resolved_servers,
    ).to_json()
