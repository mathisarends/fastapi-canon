from pydantic import TypeAdapter

from .internal import WebSocketRouteInfo

CALCULATOR_OPERATIONS: WebSocketRouteInfo[None, list[str]] = WebSocketRouteInfo(
    method="calculator.operations",
    result_adapter=TypeAdapter(list[str]),
    params_adapter=TypeAdapter(None),
    connection="websocket",
)
