import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from fastapi import WebSocket

from fastapi_canon.websockets.dependencies import (
    RpcInjectedParameter,
    as_resolver,
    connection_scope,
    injected_parameter,
)
from fastapi_canon.websockets.endpoints import RpcAnyEndpoint

from .handlers import RouterHandlers
from .serving import OBSERVED_SOCKET_KEY


@dataclass(frozen=True, slots=True)
class _HandlerParameters:
    injected: tuple[RpcInjectedParameter, ...]
    parameters: tuple[inspect.Parameter, ...]
    websocket: str | None


def custom_handler(
    handlers: RouterHandlers,
    endpoint: RpcAnyEndpoint,
    function: Callable[..., Awaitable[None]],
) -> Callable[..., Awaitable[None]]:
    if not inspect.iscoroutinefunction(function):
        raise TypeError("handler= expects an async function")
    signature = inspect.signature(function)
    declared = _handler_parameters(endpoint, function, signature)
    parameters = list(declared.parameters)
    websocket_name = declared.websocket
    if websocket_name is None:
        websocket_name = _parameter_name(signature, "_canon_websockets_websocket")
        parameters.append(
            inspect.Parameter(
                websocket_name, inspect.Parameter.KEYWORD_ONLY, annotation=WebSocket
            )
        )
    context_name = _parameter_name(signature, "_canon_websockets_context")
    parameters.extend(handlers.context_parameters(context_name))

    # smelt: ignore-next[typing/implicit-keyword-contract] -- dynamic signature
    async def handler(**arguments: Any) -> None:
        websocket = arguments[websocket_name]
        observe = websocket.scope.get(OBSERVED_SOCKET_KEY)
        if observe is not None:
            websocket = await observe()
            arguments[websocket_name] = websocket
        if websocket_name not in signature.parameters:
            arguments.pop(websocket_name)
        context = arguments.pop(context_name, None)
        context = await handlers.serving_context(websocket, endpoint, context)
        resolver = as_resolver(handlers.resolution.resolver_for(websocket))
        async with connection_scope(resolver, context) as scoped:
            for parameter in declared.injected:
                arguments[parameter.name] = await scoped.resolve(parameter.dependency)
            await function(**arguments)

    handler.__dict__["__signature__"] = inspect.Signature(parameters)
    handler.__annotations__ = {
        parameter.name: parameter.annotation for parameter in parameters
    }
    handler.__annotations__["return"] = type(None)
    return handlers.resolution.wrap(handler)


def _handler_parameters(
    endpoint: RpcAnyEndpoint,
    function: Callable[..., Awaitable[None]],
    signature: inspect.Signature,
) -> _HandlerParameters:
    hints = get_type_hints(function, include_extras=True)
    injected: list[RpcInjectedParameter] = []
    parameters: list[inspect.Parameter] = []
    websocket_name = None
    for parameter in signature.parameters.values():
        _check_kind(parameter)
        annotation = hints.get(parameter.name, parameter.annotation)
        dependency = injected_parameter(parameter.name, annotation)
        if dependency is not None:
            _check_injected_context(endpoint, parameter.name, dependency)
            injected.append(dependency)
            continue
        base_type = (
            get_args(annotation)[0]
            if get_origin(annotation) is Annotated
            else annotation
        )
        _check_plain_context(endpoint, parameter.name, base_type)
        if base_type is WebSocket:
            websocket_name = parameter.name
        parameters.append(parameter.replace(annotation=annotation))
    return _HandlerParameters(tuple(injected), tuple(parameters), websocket_name)


def _check_kind(parameter: inspect.Parameter) -> None:
    if parameter.kind in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.VAR_POSITIONAL,
        inspect.Parameter.VAR_KEYWORD,
    ):
        raise TypeError(
            f"Custom RPC handler parameter {parameter.name!r} must be "
            "positional-or-keyword or keyword-only"
        )


def _check_injected_context(
    endpoint: RpcAnyEndpoint, name: str, dependency: RpcInjectedParameter
) -> None:
    context = endpoint.context
    injected = dependency.dependency
    if (
        context is not None
        and injected is not context
        and inspect.isclass(injected)
        and issubclass(injected, context)
    ):
        raise TypeError(
            f"Custom RPC handler parameter {name!r} must "
            f"inject the declared context type {context.__name__}"
        )


def _check_plain_context(endpoint: RpcAnyEndpoint, name: str, base_type: Any) -> None:
    context = endpoint.context
    if (
        context is not None
        and inspect.isclass(base_type)
        and issubclass(base_type, context)
    ):
        raise TypeError(
            f"Custom RPC handler parameter {name!r} must use "
            f"Inject[{context.__name__}] for the endpoint context"
        )


def _parameter_name(signature: inspect.Signature, name: str) -> str:
    while name in signature.parameters:
        name = "_" + name
    return name
