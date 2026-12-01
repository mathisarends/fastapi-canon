from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import Parameter, iscoroutinefunction, signature
from typing import Any, get_type_hints

from dishka import AsyncContainer, Scope

from fastapi_canon.routing import Inject as Inject
from fastapi_canon.routing.injection import injected_dependency

_ACTIVE: ContextVar[AsyncContainer] = ContextVar("canon_mcp_container")
_APPLICATION: ContextVar[AsyncContainer] = ContextVar("canon_mcp_application")


class McpScope:
    """Own an independent MCP REQUEST scope while borrowing an APP container.

    Register this reusable factory at APP scope. Enter it inside the task that
    owns an operation, and keep result conversion inside the context manager.
    The caller owns task cancellation, shielding and deduplication.
    """

    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    @asynccontextmanager
    async def __call__(self) -> AsyncGenerator[AsyncContainer, None]:
        async with self._container(scope=Scope.REQUEST) as scoped:
            token = _ACTIVE.set(scoped)
            try:
                yield scoped
            finally:
                _ACTIVE.reset(token)


def inject_handler(
    function: Callable[..., Any],
    *,
    prepare_background_result: Callable[[Any], Any] | None = None,
) -> Callable[..., Any]:
    hints = get_type_hints(function, include_extras=True)
    sig = signature(function)
    dependencies: dict[str, Any] = {}
    for name, annotation in hints.items():
        dependency = injected_dependency(annotation)
        if dependency is not None:
            dependencies[name] = dependency
    if not dependencies:
        return function
    if not iscoroutinefunction(function):
        raise TypeError("MCP Inject[T] requires an async handler")
    if "return" in dependencies:
        raise TypeError("Inject[T] is only supported on parameters")

    async def call(container: AsyncContainer, arguments: dict[str, Any]) -> Any:
        for name, dependency in dependencies.items():
            arguments[name] = await container.get(dependency)
        return await function(**arguments)

    @wraps(function)
    async def injected(**arguments: Any) -> Any:
        active = _ACTIVE.get(None)
        if active is not None:
            return await call(active, arguments)
        application = _APPLICATION.get(None)
        if application is None:
            raise RuntimeError("MCP injection requires an active Canon composition")
        async with McpScope(application)() as scoped:
            result = await call(scoped, arguments)
            if prepare_background_result is not None:
                return prepare_background_result(result)
            return result

    parameters = [
        parameter.replace(annotation=hints.get(name, parameter.annotation))
        for name, parameter in sig.parameters.items()
        if name not in dependencies
    ]
    if any(parameter.kind is Parameter.POSITIONAL_ONLY for parameter in parameters):
        raise TypeError("MCP handlers do not support positional-only parameters")
    injected.__signature__ = sig.replace(  # type: ignore[attr-defined]  # Public inspect signature override.
        parameters=parameters,
        return_annotation=hints.get("return", sig.return_annotation),
    )
    injected.__annotations__ = {
        name: value for name, value in hints.items() if name not in dependencies
    }
    return injected


@contextmanager
def application_container(container: AsyncContainer) -> Generator[None]:
    """Let work started here, such as a task worker, open its own request scopes."""
    token = _APPLICATION.set(container)
    try:
        yield
    finally:
        _APPLICATION.reset(token)


@asynccontextmanager
async def request_scope(
    container: AsyncContainer,
) -> AsyncGenerator[AsyncContainer, None]:
    async with McpScope(container)() as scoped:
        yield scoped
