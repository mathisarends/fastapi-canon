import inspect
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Annotated, Any, NamedTuple, get_type_hints

from fastapi import Depends, WebSocket
from starlette.concurrency import run_in_threadpool

from fastapi_canon.websockets.dependencies import (
    RpcResolver,
    injected_parameter,
)


class _CompiledHook(NamedTuple):
    dependency: Callable[..., Any]
    provided_types: tuple[type[Any], ...]


class ContextDependencies:
    def __init__(
        self,
        context: Callable[..., Any],
        hooks: Sequence[Callable[..., Any]],
        scope: Callable[[WebSocket], AbstractAsyncContextManager[RpcResolver]],
        adapt: Callable[[Callable[..., Any]], Callable[..., Any]],
    ) -> None:
        self._hooks = _hooks_by_type(hooks)
        self._compiled: dict[Callable[..., Any], _CompiledHook] = {}
        self._visiting: set[Callable[..., Any]] = set()
        self._getters: dict[type[Any], Callable[..., Any]] = {}
        self._adapt = adapt
        self._preparation = _preparation(scope)
        for hook in hooks:
            self._compile(hook)
        compiled = self._compile(context, root=True)
        self.dependency = compiled.dependency
        self._provided_types = compiled.provided_types

    @property
    def provided_types(self) -> tuple[type[Any], ...]:
        return self._provided_types

    def _compile(
        self, function: Callable[..., Any], *, root: bool = False
    ) -> _CompiledHook:
        if function in self._visiting:
            raise TypeError(f"Cyclic context hooks involving {function.__qualname__}")
        if not root and function in self._compiled:
            return self._compiled[function]
        result_type = _result_type(function)
        provided = [result_type]
        self._visiting.add(function)
        adapted = self._adapt(function)
        signature = inspect.signature(adapted)
        hints = get_type_hints(adapted, include_extras=True)
        parameters = []
        for parameter in signature.parameters.values():
            if parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise TypeError(
                    f"Context hook parameter {parameter.name!r} must be "
                    "positional-or-keyword or keyword-only"
                )
            annotation = hints.get(parameter.name, parameter.annotation)
            injected = injected_parameter(parameter.name, annotation)
            if injected is not None:
                hook = self._hooks.get(injected.dependency)
                if hook is None:
                    dependency = self._getter(injected.dependency)
                else:
                    compiled = self._compile(hook)
                    dependency = compiled.dependency
                    provided.extend(compiled.provided_types)
                annotation = Annotated[Any, Depends(dependency)]
                parameter = parameter.replace(default=inspect.Parameter.empty)
            parameters.append(parameter.replace(annotation=annotation))
        scope_name = "_canon_preparation"
        while scope_name in signature.parameters:
            scope_name += "_"
        parameters.append(
            inspect.Parameter(
                scope_name,
                inspect.Parameter.KEYWORD_ONLY,
                annotation=Annotated[Preparation, Depends(self._preparation)],
            )
        )

        # smelt: ignore-next[typing/implicit-keyword-contract] -- resolved handler args
        async def invoke(**arguments: Any) -> Any:
            preparation: Preparation = arguments.pop(scope_name)
            result = (
                await adapted(**arguments)
                if inspect.iscoroutinefunction(adapted)
                else await run_in_threadpool(adapted, **arguments)
            )
            preparation.values[result_type] = result
            if root:
                await preparation.stack.aclose()
                return dict(preparation.values)
            return result

        invoke.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]  # Public FastAPI signature adapter.
        invoke.__annotations__ = {
            parameter.name: parameter.annotation for parameter in parameters
        }
        invoke.__annotations__["return"] = dict if root else result_type
        self._visiting.remove(function)
        compiled = _CompiledHook(invoke, tuple(dict.fromkeys(provided)))
        if not root:
            self._compiled[function] = compiled
        return compiled

    def _getter(self, dependency: type[Any]) -> Callable[..., Any]:
        if dependency not in self._getters:

            async def resolve(
                preparation: Annotated[Preparation, Depends(self._preparation)],
            ) -> Any:
                return await preparation.resolver.resolve(dependency)

            self._getters[dependency] = resolve
        return self._getters[dependency]


class Preparation:
    def __init__(
        self,
        resolver: RpcResolver,
        stack: AsyncExitStack,
    ) -> None:
        self.resolver = resolver
        self.stack = stack
        self.values: dict[type[Any], object] = dict()


def _hooks_by_type(
    hooks: Sequence[Callable[..., Any]],
) -> dict[type[Any], Callable[..., Any]]:
    registered: dict[type[Any], Callable[..., Any]] = {}
    for hook in hooks:
        dependency = _result_type(hook)
        if dependency in registered:
            raise TypeError(f"Multiple context hooks provide {dependency.__name__}")
        registered[dependency] = hook
    return registered


def _preparation(
    scope: Callable[[WebSocket], AbstractAsyncContextManager[RpcResolver]],
) -> Callable[[WebSocket], AsyncGenerator[Preparation]]:
    async def preparation(websocket: WebSocket) -> AsyncGenerator[Preparation]:
        async with AsyncExitStack() as stack:
            resolver = await stack.enter_async_context(scope(websocket))
            yield Preparation(resolver, stack)

    return preparation


def _result_type(function: Callable[..., Any]) -> type[Any]:
    if (
        not callable(function)
        or inspect.isclass(function)
        or inspect.isasyncgenfunction(function)
        or inspect.isgeneratorfunction(function)
    ):
        raise TypeError("Context hooks must be functions returning a concrete value")
    result = get_type_hints(function).get("return")
    if result in (Any, object, type(None)) or not inspect.isclass(result):
        raise TypeError(
            f"Context hook {function.__qualname__} needs a concrete class "
            "as its return annotation"
        )
    return result
