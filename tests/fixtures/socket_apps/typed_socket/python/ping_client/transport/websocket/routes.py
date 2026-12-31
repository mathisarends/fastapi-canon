from pydantic import TypeAdapter

from .internal import WebSocketRouteInfo

MESSAGES_HEALTH: WebSocketRouteInfo[None, bool] = WebSocketRouteInfo(
    method="messages.health",
    result_adapter=TypeAdapter(bool),
    params_adapter=TypeAdapter(None),
    connection="websocket",
)
