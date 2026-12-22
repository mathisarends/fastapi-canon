from typing import Any

from fastapi_canon.websockets import RpcContract
from fastapi_canon.websockets.contract import contract_from_endpoints
from fastapi_canon.websockets.definition import RpcDefinition


def contract_of(
    definition: RpcDefinition,
    *,
    title: str = "WebSockets",
    base_url: str = "ws://localhost",
    **options: Any,
) -> RpcContract:
    return contract_from_endpoints(
        definition.endpoints,
        definition.freeze(),
        title=title,
        base_url=base_url,
        **{"description": "Typed JSON-RPC API.", **options},
    )
