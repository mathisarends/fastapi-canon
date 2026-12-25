from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import FunctionType
from typing import Any, TypedDict, Unpack, overload

from fastapi_canon.diagnostics import McpKind
from fastapi_canon.error import AnyError
from fastapi_canon.error.types import JsonValue
from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError

from .declarations import normalize_raises, reject_direct_options
from .gates import GateStep, Requirements, gate_steps


class McpOperationOptions(TypedDict, total=False):
    version: str | int | None
    title: str | None
    description: str | None
    icons: Sequence[object] | None
    tags: set[str] | None
    meta: dict[str, JsonValue] | None


class PromptOptions(McpOperationOptions, total=False):
    pass


class ToolOptions(McpOperationOptions, total=False):
    output_schema: dict[str, JsonValue] | None
    annotations: object
    app: object
    task: object
    timeout_seconds: float | None
    run_in_thread: bool


class ResourceOptions(McpOperationOptions, total=False):
    name: str | None
    mime_type: str | None
    annotations: object
    app: object
    security: object


@dataclass(frozen=True, slots=True, kw_only=True)
class McpOperation:
    kind: McpKind
    function: Callable[..., Any]
    gates: tuple[GateStep, ...]
    raises: tuple[AnyError, ...]
    options: McpOperationOptions
    declared_name: str | None = None
    uri: str | None = None

    @property
    def name(self) -> str:
        return self.uri or self.declared_name or self.function.__name__

    @property
    def label(self) -> str:
        return f"MCP {self.kind} {self.name!r}"


class McpRoutes:
    def __init__(self) -> None:
        self._operations: list[McpOperation] = []

    @property
    def operations(self) -> tuple[McpOperation, ...]:
        return tuple(self._operations)

    @overload
    def tool[Handler: Callable[..., Any]](self, function: Handler, /) -> Handler: ...

    @overload
    def tool[Handler: Callable[..., Any]](
        self,
        name: str | None = None,
        /,
        *,
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        **options: Unpack[ToolOptions],
    ) -> Callable[[Handler], Handler]: ...

    def tool(
        self,
        name: Any = None,
        /,
        *,
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        **options: Unpack[ToolOptions],
    ) -> Any:
        if isinstance(name, FunctionType):
            reject_direct_options(
                "router.mcp.tool",
                name,
                {"requires": requires, "raises": raises, **options},
            )
            return self._declare("tool", name, gates=(), raises=(), options={})
        return self._decorator(
            "tool",
            requires=requires,
            raises=raises,
            options=options,
            name=_operation_name(name),
        )

    def resource[Handler: Callable[..., Any]](
        self,
        uri: str,
        *,
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        **options: Unpack[ResourceOptions],
    ) -> Callable[[Handler], Handler]:
        if not isinstance(uri, str) or not uri:
            raise ConfigurationError("An MCP resource needs a URI")
        return self._decorator(
            "resource", requires=requires, raises=raises, options=options, uri=uri
        )

    @overload
    def prompt[Handler: Callable[..., Any]](self, function: Handler, /) -> Handler: ...

    @overload
    def prompt[Handler: Callable[..., Any]](
        self,
        name: str | None = None,
        /,
        *,
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        **options: Unpack[PromptOptions],
    ) -> Callable[[Handler], Handler]: ...

    def prompt(
        self,
        name: Any = None,
        /,
        *,
        requires: Requirements = (),
        raises: Sequence[AnyError] = (),
        **options: Unpack[PromptOptions],
    ) -> Any:
        if isinstance(name, FunctionType):
            reject_direct_options(
                "router.mcp.prompt",
                name,
                {"requires": requires, "raises": raises, **options},
            )
            return self._declare("prompt", name, gates=(), raises=(), options={})
        return self._decorator(
            "prompt",
            requires=requires,
            raises=raises,
            options=options,
            name=_operation_name(name),
        )

    def _decorator[Handler: Callable[..., Any]](
        self,
        kind: McpKind,
        *,
        requires: Requirements,
        raises: Sequence[AnyError],
        options: McpOperationOptions,
        name: str | None = None,
        uri: str | None = None,
    ) -> Callable[[Handler], Handler]:
        if "auth" in options:
            raise ConfigurationError(
                f"router.mcp.{kind} does not accept auth=. Use requires= for "
                "operation gates and Mcp(auth=...) for endpoint authentication."
            )
        gates = gate_steps(requires)
        errors = normalize_raises(raises, parameter="raises")
        exceptions = {error.error for error in errors}
        if len(exceptions) != len(errors):
            raise ErrorConfigurationError(
                "raises must not declare two errors for one exception class"
            )

        def decorate(function: Handler) -> Handler:
            return self._declare(
                kind,
                function,
                gates=gates,
                raises=errors,
                options=options,
                name=name,
                uri=uri,
            )

        return decorate

    def _declare[Handler: Callable[..., Any]](
        self,
        kind: McpKind,
        function: Handler,
        *,
        gates: tuple[GateStep, ...],
        raises: tuple[AnyError, ...],
        options: McpOperationOptions,
        name: str | None = None,
        uri: str | None = None,
    ) -> Handler:
        if not isinstance(function, FunctionType):
            raise ConfigurationError(f"An MCP {kind} must be a function")
        self._operations.append(
            McpOperation(
                kind=kind,
                function=function,
                gates=gates,
                raises=raises,
                options=options,
                declared_name=name,
                uri=uri,
            )
        )
        return function


def _operation_name(name: object) -> str | None:
    if name is not None and (not isinstance(name, str) or not name):
        raise ConfigurationError("An MCP operation name must be a non-empty string")
    return name
