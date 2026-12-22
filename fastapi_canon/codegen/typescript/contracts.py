from pathlib import Path
from typing import Any

from fastapi_canon.codegen.http_contract import streams_events
from fastapi_canon.errors import ConfigurationError

from .rpc import rpc_transport
from .schema import SchemaTypes
from .transports import Transports, sse_transport
from .webrtc import webrtc_transport


def render_transports(
    documents: dict[str, Any],
    types: SchemaTypes,
    *,
    bindings: object,
    contract: Path,
) -> Transports:
    names = _binding_names(bindings)
    if names and not documents.get("openrpc", {}).get("x-canon-sockets"):
        raise ConfigurationError("Cannot configure bindings without sockets")
    result = Transports()
    if streams_events(types.document):
        sse_transport(result, types)
    if "openrpc" in documents:
        rpc_transport(
            result, documents["openrpc"], types, bindings=names, contract=contract
        )
    if "webrtc" in documents:
        webrtc_transport(result, documents["webrtc"], types)
    return result


def _binding_names(bindings: object) -> tuple[str, ...]:
    if not isinstance(bindings, list) or not all(
        isinstance(name, str) and name.strip() for name in bindings
    ):
        raise ConfigurationError("bindings must be a list of socket binding references")
    return tuple(bindings)
