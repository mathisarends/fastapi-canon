from collections.abc import Callable, Sequence
from functools import cache
from typing import Any

from fastmcp import FastMCP
from fastmcp.tools import FunctionTool, InputRequiredToolResult
from fastmcp.utilities.components import FastMCPComponent
from mcp.types import InputRequiredResult

from fastapi_canon.diagnostics import McpKind
from fastapi_canon.error import AnyError
from fastapi_canon.routing import GateStep

from .dependencies import inject_handler
from .tool_errors import map_errors


def operation_handler(
    function: Callable[..., Any],
    errors: Sequence[AnyError],
    *,
    gates: Sequence[GateStep] = (),
    kind: McpKind = "tool",
    operation: str = "",
) -> Callable[..., Any]:
    @cache
    def tool_definition() -> FunctionTool:
        return FunctionTool.from_function(handler)

    def prepare_result(result: Any) -> Any:
        if isinstance(result, InputRequiredResult | InputRequiredToolResult):
            return result
        tool = tool_definition()
        if not tool.task_config.supports_tasks():
            return result
        converted = tool.convert_result(result)
        converted.model_dump(mode="json")
        return converted

    injected = inject_handler(
        function,
        gates=gates,
        operation=operation,
        prepare_background_result=prepare_result if kind == "tool" else None,
    )
    handler = map_errors(injected, errors, kind=kind, gated=bool(gates))
    return handler


class OperationServer(FastMCP):
    @property
    def components(self) -> tuple[FastMCPComponent, ...]:
        return local_components(self)


def local_components(server: FastMCP) -> tuple[FastMCPComponent, ...]:
    return tuple(server.local_provider._components.values())
