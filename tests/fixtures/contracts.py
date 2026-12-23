from typing import Any

from fastapi_canon.websockets.contract import WebSocketContract, contract_from_endpoints
from fastapi_canon.websockets.definition import ServiceDefinition

WEBSOCKET_SERVER: dict[str, Any] = {
    "name": "websocket",
    "url": "ws://test/ws",
    "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
}


def contract_of(
    definition: ServiceDefinition,
    *,
    title: str = "WebSockets",
    base_url: str = "ws://localhost",
    **options: Any,
) -> WebSocketContract:
    return contract_from_endpoints(
        definition.endpoints,
        definition.freeze(),
        title=title,
        base_url=base_url,
        **{"description": "Typed JSON-RPC API.", **options},
    )
