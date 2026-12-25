from collections.abc import Callable, Sequence
from functools import cache
from typing import Any, overload

from fastmcp import FastMCP
from fastmcp.tools import FunctionTool, InputRequiredToolResult
from fastmcp.utilities.components import FastMCPComponent
from mcp.types import InputRequiredResult

from fastapi_canon.error import AnyError
from fastapi_canon.routing import GateStep, McpKind

from .dependencies import inject_handler
from .tool_errors import declared_errors, map_errors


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


class McpServer(FastMCP):
    def __init__(
        self, *args: Any, raises: Sequence[AnyError] = (), **options: Any
    ) -> None:
        self._raises = declared_errors(raises)
        self._mounted: list[tuple[str | None, FastMCP]] = []
        super().__init__(*args, **options)

    @property
    def raises(self) -> tuple[AnyError, ...]:
        return self._raises

    @property
    def mounted(self) -> tuple[tuple[str | None, FastMCP], ...]:
        return tuple(self._mounted)

    @property
    def components(self) -> tuple[FastMCPComponent, ...]:
        return tuple(self.local_provider._components.values())

    def mount(
        self,
        server: FastMCP,
        namespace: str | None = None,
        tool_names: dict[str, str] | None = None,
    ) -> None:
        super().mount(server, namespace, tool_names)
        self._mounted.append((namespace, server))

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
        return operation_handler(function, (*errors, *inherited))
