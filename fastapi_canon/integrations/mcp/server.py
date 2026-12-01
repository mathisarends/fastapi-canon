from collections.abc import Callable
from functools import cache
from typing import Any, overload

from fastmcp import FastMCP
from fastmcp.tools import FunctionTool, InputRequiredToolResult
from mcp.types import InputRequiredResult

from fastapi_canon.integrations.mcp.dependencies import inject_handler


class McpServer(FastMCP):
    """FastMCP with registration-time support for Canon's Inject[T] marker."""

    def add_tool(self, tool: Any) -> Any:
        if callable(tool):
            tool = _inject_tool(tool)
        return super().add_tool(tool)

    @overload
    def tool(self, name_or_fn: Callable[..., Any], **options: Any) -> Any: ...

    @overload
    def tool(
        self, name_or_fn: str | None = None, **options: Any
    ) -> Callable[[Callable[..., Any]], Any]: ...

    def tool(self, name_or_fn: Any = None, **options: Any) -> Any:
        return self._register(super().tool, name_or_fn, options, inject=_inject_tool)

    def resource(self, uri: str, **options: Any) -> Callable[[Callable[..., Any]], Any]:
        register = super().resource(uri, **options)
        return lambda function: register(inject_handler(function))

    def prompt(self, name_or_fn: Any = None, **options: Any) -> Any:
        return self._register(super().prompt, name_or_fn, options)

    def _register(
        self,
        register: Any,
        name_or_fn: Any,
        options: dict[str, Any],
        *,
        inject: Callable[[Callable[..., Any]], Callable[..., Any]] = inject_handler,
    ) -> Any:
        if callable(name_or_fn):
            return register(inject(name_or_fn), **options)
        decorator = register(name_or_fn, **options)
        return lambda function: decorator(inject(function))


def _inject_tool(function: Callable[..., Any]) -> Callable[..., Any]:
    @cache
    def tool_definition() -> FunctionTool:
        # FastMCP attaches the tool's schema options during registration.
        return FunctionTool.from_function(injected)

    def prepare_result(result: Any) -> Any:
        if isinstance(result, InputRequiredResult | InputRequiredToolResult):
            return result
        tool = tool_definition()
        if not tool.task_config.supports_tasks():
            return result
        # Verify serialization before the worker closes the transaction.
        converted = tool.convert_result(result)
        converted.model_dump(mode="json")
        return converted

    injected = inject_handler(function, prepare_background_result=prepare_result)
    return injected
