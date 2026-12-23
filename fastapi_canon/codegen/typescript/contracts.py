from pathlib import Path
from typing import Any

from fastapi_canon.codegen.http_contract import streams_events
from fastapi_canon.errors import ConfigurationError

from .schema import SchemaTypes
from .transports import Transports, sse_transport
from .webrtc import webrtc_transport
from .websockets import websocket_transport


def render_transports(
    documents: dict[str, Any],
    types: SchemaTypes,
    *,
    bindings: tuple[str, ...],
    contract: Path,
) -> Transports:
    if bindings and not documents.get("openrpc", {}).get("x-canon-sockets"):
        raise ConfigurationError("Cannot configure bindings without sockets")
    result = Transports()
    if streams_events(types.document):
        sse_transport(result, types)
    if "openrpc" in documents:
        websocket_transport(
            result, documents["openrpc"], types, bindings=bindings, contract=contract
        )
    if "webrtc" in documents:
        webrtc_transport(result, documents["webrtc"], types)
    return result
