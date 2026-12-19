import importlib
from collections.abc import Mapping
from dataclasses import replace

from fastapi import FastAPI

from fastapi_canon.integrations.websockets.channel import WebSocketChannel
from fastapi_canon.integrations.websockets.contract import (
    RpcContract,
    ServerVariable,
    ServerVariableName,
)
from fastapi_canon.integrations.websockets.definition import RpcDefinition
from fastapi_canon.integrations.websockets.protocol import RpcProtocol
from fastapi_canon.integrations.websockets.schema.openrpc import Server


class ProtocolReferenceError(Exception):
    pass


def load_protocol(  # smelt: ignore[visibility/prefer-private-symbol] -- external API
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
    if isinstance(source, FastAPI):
        from fastapi_canon.integrations.websockets.schema.application import (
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
    if base_url is not None or variables is not None:
        raise ProtocolReferenceError(
            "base_url and variables apply only to FastAPI application sources"
        )
    if isinstance(source, RpcDefinition):
        raise ProtocolReferenceError(
            f"{reference} is an RpcDefinition; reference the FastAPI application "
            "that mounts it instead"
        )
    if isinstance(source, WebSocketChannel):
        raise ProtocolReferenceError(
            f"{reference} is a WebSocketChannel. Mount it with "
            "router.include_channel() and reference the FastAPI application"
        )
    if not isinstance(source, RpcContract):
        raise ProtocolReferenceError(
            f"{reference} is a {type(source).__name__}, not an RpcContract"
        )
    return source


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
