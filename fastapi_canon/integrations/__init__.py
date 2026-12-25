from importlib import import_module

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

__all__ = list(_MODULES)


def __getattr__(name: str) -> object:
    module = _MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
