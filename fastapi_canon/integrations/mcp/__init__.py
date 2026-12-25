from importlib import import_module
from typing import TYPE_CHECKING, Any

from .declarations import Mcp, McpMount
from .dependencies import McpScope

if TYPE_CHECKING:
    from fastapi_canon.routing import McpRoutes

    from .tool_errors import DeclaredMcpError

__all__ = [
    "DeclaredMcpError",
    "Mcp",
    "McpMount",
    "McpRoutes",
    "McpScope",
]


def __getattr__(name: str) -> Any:
    if name == "DeclaredMcpError":
        return import_module(f"{__name__}.tool_errors").DeclaredMcpError
    if name == "McpRoutes":
        return import_module("fastapi_canon.routing").McpRoutes
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
