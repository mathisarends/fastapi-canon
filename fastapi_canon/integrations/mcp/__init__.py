from importlib import import_module
from typing import TYPE_CHECKING, Any

from .declarations import Mcp, McpMount
from .dependencies import Inject, McpScope

if TYPE_CHECKING:
    from .server import McpServer
    from .tool_errors import DeclaredToolError

__all__ = [
    "DeclaredToolError",
    "Inject",
    "Mcp",
    "McpMount",
    "McpScope",
    "McpServer",
]


def __getattr__(name: str) -> Any:
    if name == "DeclaredToolError":
        return import_module(f"{__name__}.tool_errors").DeclaredToolError
    if name == "McpServer":
        return import_module(f"{__name__}.server").McpServer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
