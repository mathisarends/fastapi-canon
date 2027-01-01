from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import FunctionType
from typing import Any, Protocol, TypedDict, Unpack

from fastapi_canon.diagnostics import McpKind
from fastapi_canon.error import AnyError, ErrorDeclaration
from fastapi_canon.error.types import JsonValue
from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError

from .declarations import keyword_decorator, normalize_raises
from .gates import Requirements, gate_steps
from .steps import GateStep


class ToolHints(Protocol):
    """An MCP ``ToolAnnotations`` from ``mcp.types``."""

    @property
    def read_only_hint(self) -> bool | None:
        """Whether the tool leaves its environment unchanged."""

    @property
    def destructive_hint(self) -> bool | None:
        """Whether the tool may overwrite or delete data."""

    @property
    def idempotent_hint(self) -> bool | None:
        """Whether repeating a call with the same arguments changes nothing more."""

    @property
    def open_world_hint(self) -> bool | None:
        """Whether the tool reaches external systems."""


class ResourceHints(Protocol):
    """An MCP ``Annotations`` from ``mcp.types``."""

    @property
    def audience(self) -> Sequence[str] | None:
        """Roles the resource is meant for."""

    @property
    def priority(self) -> float | None:
        """Importance between 0 and 1."""


class McpOperationKwargs(TypedDict, total=False):
    version: str | int | None
    title: str | None
    description: str | None
    icons: Sequence[object] | None
    tags: set[str] | None
    meta: dict[str, JsonValue] | None


class PromptKwargs(McpOperationKwargs, total=False):
    pass


class ToolKwargs(McpOperationKwargs, total=False):
    output_schema: dict[str, JsonValue] | None
    annotations: ToolHints | None
    app: object
    task: object
    timeout_seconds: float | None
    run_in_thread: bool


class ResourceKwargs(McpOperationKwargs, total=False):
    name: str | None
    mime_type: str | None
    annotations: ResourceHints | None
    app: object
    security: object


@dataclass(frozen=True, slots=True, kw_only=True)
class McpOperation:
    kind: McpKind
    function: Callable[..., Any]
    gates: tuple[GateStep, ...]
    raises: tuple[AnyError, ...]
    options: McpOperationKwargs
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

    def requiring(self, steps: tuple[GateStep, ...]) -> McpRoutes:
        if all(operation.gates for operation in self._operations):
            return self
        protected = McpRoutes()
        for operation in self._operations:
            gated = operation if operation.gates else replace(operation, gates=steps)
            protected._operations.append(gated)
        return protected

    @keyword_decorator("router.mcp.tool")
    def tool[Handler: Callable[..., Any]](
        self,
        *,
        name: str | None = None,
        requires: Requirements = (),
        raises: Sequence[ErrorDeclaration] = (),
        **options: Unpack[ToolKwargs],
    ) -> Callable[[Handler], Handler]:
        _reject_mapping(options.get("annotations"), "tool", model="ToolAnnotations")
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
        raises: Sequence[ErrorDeclaration] = (),
        **options: Unpack[ResourceKwargs],
    ) -> Callable[[Handler], Handler]:
        if not isinstance(uri, str) or not uri:
            raise ConfigurationError(
                'An MCP resource needs a URI. Use @router.mcp.resource("items://all").'
            )
        _reject_mapping(options.get("annotations"), "resource", model="Annotations")
        return self._decorator(
            "resource", requires=requires, raises=raises, options=options, uri=uri
        )

    @keyword_decorator("router.mcp.prompt")
    def prompt[Handler: Callable[..., Any]](
        self,
        *,
        name: str | None = None,
        requires: Requirements = (),
        raises: Sequence[ErrorDeclaration] = (),
        **options: Unpack[PromptKwargs],
    ) -> Callable[[Handler], Handler]:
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
        raises: Sequence[ErrorDeclaration],
        options: McpOperationKwargs,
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
        options: McpOperationKwargs,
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


def _reject_mapping(annotations: object, kind: McpKind, *, model: str) -> None:
    if isinstance(annotations, Mapping):
        raise ConfigurationError(
            f"router.mcp.{kind} does not accept a dict for annotations=. "
            f"Use {model}(...) from mcp.types."
        )


def _operation_name(name: object) -> str | None:
    if name is not None and (not isinstance(name, str) or not name):
        raise ConfigurationError("An MCP operation name must be a non-empty string")
    return name
