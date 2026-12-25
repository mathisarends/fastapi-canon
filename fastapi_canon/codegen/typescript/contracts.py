from pathlib import Path
from typing import Any

from fastapi_canon.codegen.streams import SdkStreams

from .operations import http_operations
from .schema import SchemaTypes
from .transports import Transports, sse_transport
from .webrtc import webrtc_transport
from .websockets import websocket_transport


def render_transports(
    documents: dict[str, Any],
    types: SchemaTypes,
    *,
    streams: SdkStreams,
    bindings: tuple[str, ...],
    contract: Path,
) -> Transports:
    result = Transports()
    result.operations.extend(http_operations(types))
    if streams.contract.operations:
        sse_transport(result, streams)
    if "openrpc" in documents:
        websocket_transport(
            result, documents["openrpc"], types, bindings=bindings, contract=contract
        )
    if "webrtc" in documents:
        webrtc_transport(result, documents["webrtc"], types)
    return result
