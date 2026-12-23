from collections.abc import Callable, Sequence
from functools import cache
from typing import Any, overload

from fastmcp import FastMCP
from fastmcp.tools import FunctionTool, InputRequiredToolResult
from mcp.types import InputRequiredResult

from fastapi_canon.error import AnyError

from .dependencies import inject_handler, injected_types
from .tool_errors import declared_errors, map_errors


class McpServer(FastMCP):
    def __init__(
        self, *args: Any, raises: Sequence[AnyError] = (), **options: Any
    ) -> None:
        self._raises = declared_errors(raises)
        self._injections: list[tuple[str, tuple[Any, ...]]] = []
        self._mounted: list[tuple[str | None, FastMCP]] = []
        super().__init__(*args, **options)

    @property
    def injections(self) -> tuple[tuple[str, tuple[Any, ...]], ...]:
        return tuple(self._injections)

    @property
    def mounted(self) -> tuple[tuple[str | None, FastMCP], ...]:
        return tuple(self._mounted)

    def mount(
        self,
        server: FastMCP,
        namespace: str | None = None,
        tool_names: dict[str, str] | None = None,
    ) -> None:
        super().mount(server, namespace, tool_names)
        self._mounted.append((namespace, server))

    def add_tool(self, tool: Any) -> Any:
        if not callable(tool):
            return super().add_tool(tool)
        return super().add_tool(self._handler(tool, name=tool.__name__))

    @overload
    def tool(
        self,
        name_or_fn: Callable[..., Any],
        *,
        name: str | None = None,
        raises: Sequence[AnyError] = (),
        **options: Any,
    ) -> Any: ...

    @overload
    def tool(
        self,
        name_or_fn: str | None = None,
        *,
        name: str | None = None,
        raises: Sequence[AnyError] = (),
        **options: Any,
    ) -> Callable[[Callable[..., Any]], Any]: ...

    def tool(
        self,
        name_or_fn: Any = None,
        *,
        name: str | None = None,
        raises: Sequence[AnyError] = (),
        **options: Any,
    ) -> Any:
        errors = declared_errors(raises)
        if callable(name_or_fn):
            label = _component_name(None, name, name_or_fn)
            handler = self._handler(name_or_fn, errors, name=label)
            return super().tool(handler, name=name, **options)
        decorator = super().tool(name_or_fn, name=name, **options)
        return lambda function: decorator(
            self._handler(
                function, errors, name=_component_name(name_or_fn, name, function)
            )
        )

    def resource(self, uri: str, **options: Any) -> Callable[[Callable[..., Any]], Any]:
        register = super().resource(uri, **options)
        return lambda function: register(self._injected(function, f"resource {uri!r}"))

    def prompt(
        self, name_or_fn: Any = None, *, name: str | None = None, **options: Any
    ) -> Any:
        if callable(name_or_fn):
            label = _component_name(None, name, name_or_fn)
            handler = self._injected(name_or_fn, f"prompt {label!r}")
            return super().prompt(handler, name=name, **options)
        decorator = super().prompt(name_or_fn, name=name, **options)
        return lambda function: decorator(
            self._injected(
                function, f"prompt {_component_name(name_or_fn, name, function)!r}"
            )
        )

    def _injected(
        self,
        function: Callable[..., Any],
        component: str,
        *,
        prepare_background_result: Callable[[Any], Any] | None = None,
    ) -> Callable[..., Any]:
        handler = inject_handler(
            function, prepare_background_result=prepare_background_result
        )
        dependencies = injected_types(handler)
        if dependencies:
            self._injections.append((component, dependencies))
        return handler

    def _handler(
        self,
        function: Callable[..., Any],
        errors: Sequence[AnyError] = (),
        *,
        name: str,
    ) -> Callable[..., Any]:
        own = {error.exception for error in errors}
        inherited = (error for error in self._raises if error.exception not in own)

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

        injected = self._injected(
            function, f"tool {name!r}", prepare_background_result=prepare_result
        )
        handler = map_errors(injected, (*errors, *inherited))
        return handler


def _component_name(
    positional: str | None, name: str | None, function: Callable[..., Any]
) -> str:
    if positional is not None:
        return positional
    return function.__name__ if name is None else name
