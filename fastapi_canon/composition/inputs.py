from typing import ForwardRef

from fastapi_canon.logging.activation import Logging as Logging

Database = ForwardRef("Database", module="fastapi_canon.integrations.database.database")
Instrumentation = ForwardRef(
    "Instrumentation", module="fastapi_canon.integrations.opentelemetry.declarations"
)
Mcp = ForwardRef("Mcp", module="fastapi_canon.integrations.mcp.declarations")
McpMount = ForwardRef("McpMount", module="fastapi_canon.integrations.mcp.declarations")
Telemetry = ForwardRef(
    "Telemetry", module="fastapi_canon.integrations.opentelemetry.declarations"
)
WebRTC = ForwardRef("WebRTC", module="fastapi_canon.integrations.webrtc.declarations")
WebSocket = ForwardRef("WebSocket", module="fastapi_canon.websockets.websocket")
