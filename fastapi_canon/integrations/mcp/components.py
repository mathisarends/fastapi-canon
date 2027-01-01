from collections.abc import Callable, Sequence
from functools import cache
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.tools import FunctionTool, InputRequiredToolResult, Tool
from fastmcp.utilities.components import FastMCPComponent
from fastmcp.utilities.versions import VersionSpec
from mcp.types import InputRequiredResult

from fastapi_canon.diagnostics import McpKind
from fastapi_canon.error import AnyError
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.routing import GateStep, gate_errors, gate_names

from .admission import GateAdmission
from .dependencies import inject_handler, operation_request
from .tool_errors import Translation, map_errors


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
    handler = map_errors(injected, errors, kind=kind)
    return handler


class OperationServer(FastMCP):
    @property
    def components(self) -> tuple[FastMCPComponent, ...]:
        return local_components(self)


def local_components(server: FastMCP) -> tuple[FastMCPComponent, ...]:
    return tuple(server.local_provider._components.values())


class MountGate(Middleware):
    def __init__(
        self, server: FastMCP, steps: tuple[GateStep, ...], declaration: str
    ) -> None:
        self.declaration = declaration
        self.names = gate_names(step.dependency for step in steps)
        self.admission = GateAdmission(steps, {}, operation=declaration)
        self.errors = gate_errors(steps)
        self._validate_tools(server)

    def _validate_tools(self, server: FastMCP) -> None:
        for component in local_components(server):
            if isinstance(component, Tool):
                _require_foreground(component, self.declaration)

    async def _authorize(self, kind: McpKind) -> None:
        with Translation(kind, self.errors)():
            await self.admission(operation_request(self.declaration), {})

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        await self._authorize("tool")
        return await call_next(context)

    async def on_get_prompt(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        await self._authorize("prompt")
        return await call_next(context)

    async def on_read_resource(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        await self._authorize("resource")
        return await call_next(context)


class GuardedMount(FastMCP):
    def __init__(self, server: FastMCP, gate: MountGate) -> None:
        super().__init__(
            server.name,
            middleware=[gate],
            mask_error_details=server._mask_error_details,
        )
        self.declaration = gate.declaration
        self.mount(server)

    async def get_tool(
        self, name: str, version: VersionSpec | None = None
    ) -> Tool | None:
        tool = await super().get_tool(name, version)
        if tool is not None:
            _require_foreground(tool, self.declaration)
        return tool


def _require_foreground(tool: Tool, declaration: str) -> None:
    if tool.task_config.supports_tasks():
        raise FeatureConfigurationError(
            f"Tool {tool.name!r} on {declaration} runs in the background. "
            "Disable tasks on the tool or move it to a mount without gates."
        )
