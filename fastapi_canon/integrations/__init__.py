from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi_canon.logging.activation import Logging
    from fastapi_canon.logging.config import Redaction, RequestLogging

    from .database.database import Database
    from .database.migrations import AlembicMigrations
    from .environment import Settings
    from .mcp.declarations import Mcp, McpMount
    from .opentelemetry.declarations import Instrumentation, Telemetry
    from .webrtc.declarations import WebRTC
    from .webrtc.peer import Peer
    from .webrtc.signaling import IceServer
else:
    _MODULES = {
        "AlembicMigrations": ".database.migrations",
        "Database": ".database.database",
        "IceServer": ".webrtc.signaling",
        "Instrumentation": ".opentelemetry.declarations",
        "Logging": "fastapi_canon.logging.activation",
        "Mcp": ".mcp.declarations",
        "McpMount": ".mcp.declarations",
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
    "AlembicMigrations",
    "Database",
    "IceServer",
    "Instrumentation",
    "Logging",
    "Mcp",
    "McpMount",
    "Peer",
    "Redaction",
    "RequestLogging",
    "Settings",
    "Telemetry",
    "WebRTC",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
