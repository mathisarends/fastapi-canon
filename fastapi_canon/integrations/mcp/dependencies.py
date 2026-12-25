from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import Parameter, iscoroutinefunction, signature
from typing import Any, get_type_hints

from dishka import AsyncContainer, Scope
from fastapi import FastAPI, Request
from starlette.requests import HTTPConnection

from fastapi_canon.errors import ConfigurationError, ContainerUnavailableError
from fastapi_canon.routing import (
    GateStep,
    GateValues,
    SessionGateValues,
    bind_gate_values,
    gate_scope,
    injected_dependency,
)

from .admission import GateAdmission, admission_request

_ACTIVE: ContextVar[AsyncContainer] = ContextVar("canon_mcp_container")
_APPLICATION: ContextVar[AsyncContainer] = ContextVar("canon_mcp_application")
_CONNECTION: ContextVar[Request] = ContextVar("canon_mcp_connection")
_INJECTED = "__canon_mcp_injected__"


class McpScope:
    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    @asynccontextmanager
    async def __call__(self) -> AsyncGenerator[AsyncContainer, None]:
        async with self._container(scope=Scope.REQUEST) as scoped:
            with _bound(_ACTIVE, scoped):
                yield scoped


@asynccontextmanager
async def operation_scope(
    container: AsyncContainer | None, request: Request | None, *, app: FastAPI
) -> AsyncGenerator[None]:
    async with AsyncExitStack() as stack:
        connection = None if request is None else admission_request(request, app, stack)
        if container is not None:
            scoped = await stack.enter_async_context(
                container(context=_context(connection), scope=Scope.REQUEST)
            )
            stack.enter_context(_bound(_ACTIVE, scoped))
            if connection is not None:
                connection.state.dishka_container = scoped
        if connection is not None:
            stack.enter_context(_bound(_CONNECTION, connection))
        yield


def inject_handler(  # noqa: C901 -- nested call wrapper for each handler kind
    function: Callable[..., Any],
    *,
    gates: Sequence[GateStep] = (),
    operation: str = "",
    prepare_background_result: Callable[[Any], Any] | None = None,
) -> Callable[..., Any]:
    hints = get_type_hints(function, include_extras=True)
    sig = signature(function)
    dependencies: dict[str, Any] = {}
    for name, annotation in hints.items():
        dependency = injected_dependency(annotation)
        if dependency is not None:
            dependencies[name] = dependency
    if not dependencies and not gates:
        return function
    if not iscoroutinefunction(function):
        raise ConfigurationError("MCP Inject[T] and requires= need an async handler")
    if "return" in dependencies:
        raise ConfigurationError("Inject[T] is only supported on parameters")
    parameters = [
        parameter.replace(annotation=hints.get(name, parameter.annotation))
        for name, parameter in sig.parameters.items()
        if name not in dependencies
    ]
    if any(parameter.kind is Parameter.POSITIONAL_ONLY for parameter in parameters):
        raise ConfigurationError(
            "MCP handlers do not support positional-only parameters"
        )
    admission = (
        GateAdmission(
            gates,
            {parameter.name: parameter.annotation for parameter in parameters},
            operation=operation,
        )
        if gates
        else None
    )

    async def call(
        container: AsyncContainer | None,
        arguments: dict[str, Any],
        values: GateValues | None,
    ) -> Any:
        for name, dependency in dependencies.items():
            arguments[name] = await _resolve(dependency, container, values)
        return await function(**arguments)

    @wraps(function)
    async def injected(**arguments: Any) -> Any:
        connection = _CONNECTION.get(None)
        values: GateValues | None = None
        if admission is not None:
            if connection is None:
                raise ContainerUnavailableError(
                    f"{operation or 'The MCP operation'} has gates, which need "
                    "the HTTP request of the call"
                )
            values = await admission(connection, arguments)
        elif connection is not None:
            values = gate_scope(connection)
        active = _ACTIVE.get(None)
        if active is not None or all(
            values is not None and dependency in values
            for dependency in dependencies.values()
        ):
            return await call(active, arguments, values)
        application = _APPLICATION.get(None)
        if application is None:
            raise ContainerUnavailableError(
                "MCP injection requires an active Canon composition"
            )
        async with McpScope(application)() as scoped:
            result = await call(scoped, arguments, values)
            if prepare_background_result is not None:
                return prepare_background_result(result)
            return result

    injected.__signature__ = sig.replace(  # type: ignore[attr-defined]  # Public inspect signature override.
        parameters=parameters,
        return_annotation=hints.get("return", sig.return_annotation),
    )
    injected.__annotations__ = {
        name: value for name, value in hints.items() if name not in dependencies
    }
    supplied = frozenset() if admission is None else admission.supplied
    services = () if admission is None else admission.services
    injected.__dict__[_INJECTED] = tuple(
        dict.fromkeys(
            dependency
            for dependency in (*services, *dependencies.values())
            if dependency not in supplied
        )
    )
    return injected


def injected_types(handler: object) -> tuple[Any, ...]:
    return getattr(handler, _INJECTED, ())


@contextmanager
def application_container(container: AsyncContainer) -> Generator[None]:
    with _bound(_APPLICATION, container):
        yield


@asynccontextmanager
async def request_scope(
    container: AsyncContainer,
) -> AsyncGenerator[AsyncContainer, None]:
    async with McpScope(container)() as scoped:
        yield scoped


async def _resolve(
    dependency: Any, container: AsyncContainer | None, values: GateValues | None
) -> Any:
    if values is not None and dependency in values:
        return values.get(dependency)
    if container is None:
        raise ContainerUnavailableError(
            "MCP injection requires an active Canon composition"
        )
    service = await container.get(dependency)
    return bind_gate_values(service, values)


def _context(connection: Request | None) -> dict[type[Any], object]:
    if connection is None:
        values = GateValues()
        return {GateValues: values, SessionGateValues: values}
    scope = gate_scope(connection)
    return {
        Request: connection,
        HTTPConnection: connection,
        GateValues: scope,
        SessionGateValues: scope,
    }


@contextmanager
def _bound[ValueT](variable: ContextVar[ValueT], value: ValueT) -> Generator[None]:
    token = variable.set(value)
    try:
        yield
    finally:
        variable.reset(token)
