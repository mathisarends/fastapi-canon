from collections.abc import Callable, Sequence
from functools import cache
from typing import Any, overload

from fastmcp import FastMCP
from fastmcp.tools import FunctionTool, InputRequiredToolResult
from mcp.types import InputRequiredResult

from fastapi_canon.error import AnyError
from fastapi_canon.integrations.mcp.dependencies import inject_handler
from fastapi_canon.integrations.mcp.tool_errors import declared_errors, map_errors


class McpServer(FastMCP):
    """FastMCP with Canon's Inject[T] marker and declared tool errors.

    ``raises`` applies to every tool registered here; a tool's own ``raises`` adds
    errors and replaces the server's error for the same exception class.
    """

    def __init__(
        self, *args: Any, raises: Sequence[AnyError] = (), **options: Any
    ) -> None:
        self._raises = declared_errors(raises)
        super().__init__(*args, **options)

    def add_tool(self, tool: Any) -> Any:
        return super().add_tool(self._handler(tool) if callable(tool) else tool)

    @overload
    def tool(
        self,
        name_or_fn: Callable[..., Any],
        *,
        raises: Sequence[AnyError] = (),
        **options: Any,
    ) -> Any: ...

    @overload
    def tool(
        self,
        name_or_fn: str | None = None,
        *,
        raises: Sequence[AnyError] = (),
        **options: Any,
    ) -> Callable[[Callable[..., Any]], Any]: ...

    def tool(
        self,
        name_or_fn: Any = None,
        *,
        raises: Sequence[AnyError] = (),
        **options: Any,
    ) -> Any:
        errors = declared_errors(raises)
        if callable(name_or_fn):
            return super().tool(self._handler(name_or_fn, errors), **options)
        decorator = super().tool(name_or_fn, **options)
        return lambda function: decorator(self._handler(function, errors))

    def resource(self, uri: str, **options: Any) -> Callable[[Callable[..., Any]], Any]:
        register = super().resource(uri, **options)
        return lambda function: register(inject_handler(function))

    def prompt(self, name_or_fn: Any = None, **options: Any) -> Any:
        if callable(name_or_fn):
            return super().prompt(inject_handler(name_or_fn), **options)
        decorator = super().prompt(name_or_fn, **options)
        return lambda function: decorator(inject_handler(function))

    def _handler(
        self, function: Callable[..., Any], errors: Sequence[AnyError] = ()
    ) -> Callable[..., Any]:
        own = {error.exception for error in errors}
        inherited = (error for error in self._raises if error.exception not in own)

        @cache
        def tool_definition() -> FunctionTool:
            # FastMCP attaches task and schema options to the outermost wrapper.
            return FunctionTool.from_function(handler)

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
        handler = map_errors(injected, (*errors, *inherited))
        return handler
