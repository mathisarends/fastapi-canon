from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi_canon.logging.activation import Logging
    from fastapi_canon.logging.config import JobLogging, Redaction, RequestLogging

    from .database.database import Database
    from .environment import Settings
    from .mcp.declarations import Mcp, McpMount
    from .opentelemetry.declarations import Instrumentation, OperationSpans, Telemetry
    from .webrtc.declarations import WebRTC
    from .webrtc.peer import Peer
    from .webrtc.signaling import IceServer
else:
    _MODULES = {
        "Database": ".database.database",
        "IceServer": ".webrtc.signaling",
        "Instrumentation": ".opentelemetry.declarations",
        "JobLogging": "fastapi_canon.logging.config",
        "Logging": "fastapi_canon.logging.activation",
        "Mcp": ".mcp.declarations",
        "McpMount": ".mcp.declarations",
        "OperationSpans": ".opentelemetry.declarations",
        "Peer": ".webrtc.peer",
        "Redaction": "fastapi_canon.logging.config",
        "RequestLogging": "fastapi_canon.logging.config",
        "Settings": ".environment",
        "Telemetry": ".opentelemetry.declarations",
        "WebRTC": ".webrtc.declarations",
    }

    def __getattr__(name: str) -> object:
        module = _MODULES.get(name)
        if module is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        value = getattr(import_module(module, __name__), name)
        globals()[name] = value
        return value


__all__ = [
    "Database",
    "IceServer",
    "Instrumentation",
    "JobLogging",
    "Logging",
    "Mcp",
    "McpMount",
    "OperationSpans",
    "Peer",
    "Redaction",
    "RequestLogging",
    "Settings",
    "Telemetry",
    "WebRTC",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
