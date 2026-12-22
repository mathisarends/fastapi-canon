from typing import Any

from fastapi_canon.codegen.http_contract import streams_events

from .rpc import rpc_transport
from .schema import SchemaTypes
from .transports import Transports, sse_transport
from .webrtc import webrtc_transport


def render_transports(documents: dict[str, Any], types: SchemaTypes) -> Transports:
    result = Transports()
    if streams_events(types.document):
        sse_transport(result, types)
    if "openrpc" in documents:
        rpc_transport(result, documents["openrpc"], types)
    if "webrtc" in documents:
        webrtc_transport(result, documents["webrtc"], types)
    return result
