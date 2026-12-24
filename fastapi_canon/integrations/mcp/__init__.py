from importlib import import_module
from typing import TYPE_CHECKING, Any

from .declarations import Mcp, McpMount
from .dependencies import McpScope

if TYPE_CHECKING:
    from .tool_errors import DeclaredToolError

__all__ = [
    "DeclaredToolError",
    "Mcp",
    "McpMount",
    "McpScope",
]


def __getattr__(name: str) -> Any:
    if name == "DeclaredToolError":
        return import_module(f"{__name__}.tool_errors").DeclaredToolError
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
