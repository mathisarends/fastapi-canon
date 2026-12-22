import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from typing import Annotated, Any

from fastapi import Depends, WebSocket

from fastapi_canon.error import AnyError
from fastapi_canon.routing import (
    ADMISSION,
    Admission,
    IdentityScope,
    identity_scope,
)
from fastapi_canon.websockets.connection import RpcBeforeAccept, chain_rejections
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.dependencies import RpcResolverLike
from fastapi_canon.websockets.endpoints import RpcAnyEndpoint, RpcEndpoint
from fastapi_canon.websockets.errors import contract_rejections, rejecting_contracts
from fastapi_canon.websockets.options import DefinitionOptions, ServeOptions

from .resolution import (
    FastApiResolver,
    Resolution,
    RouterContext,
    resolution,
    router_context,
)
from .serving import reject_failures, serve_websocket


@dataclass(frozen=True, slots=True)
class RouterHandlers:
    service: RpcDefinition
    resolution: Resolution
    context: RouterContext
    defaults: ServeOptions

    @property
    def before_accept(self) -> RpcBeforeAccept | None:
        return self.defaults.before_accept

    def endpoint_context(self, declared: type[Any]) -> type[Any]:
        return self.context.select(declared)

    def with_defaults(self, options: ServeOptions | None) -> ServeOptions:
        selected = ServeOptions() if options is None else options
        resolver = selected.resolver
        rejections = selected.rejections
        return replace(
            selected,
            resolver=self.resolution.resolver if resolver is None else resolver,
            rejections=self.defaults.rejections if rejections is None else rejections,
        )

    def serve_options(
        self,
        endpoint: RpcAnyEndpoint,
        websocket: WebSocket,
        context: Mapping[type[Any], object] | None,
    ) -> ServeOptions:
        base = (
            ServeOptions(rejections=self.defaults.rejections)
            if endpoint.service is self.service
            else replace(self.defaults, middleware=())
        )
        return replace(
            base, resolver=self.resolution.resolver_for(websocket), context=context
        )

    def context_parameters(self, name: str) -> list[inspect.Parameter]:
        if self.context.dependency is None:
            return []
        return [
            inspect.Parameter(
                name,
                inspect.Parameter.KEYWORD_ONLY,
                annotation=Annotated[Any, Depends(self.context.dependency)],
            )
        ]

    def check_context(self, endpoint: RpcAnyEndpoint) -> None:
        declared = endpoint.context
        provided = self.context.provided
        if declared is None and provided is None:
            return
        if declared is None or provided is None or not issubclass(provided, declared):
            raise TypeError(
                f"RPC endpoint {endpoint.name!r} declares context "
                f"{_type_name(declared)}, but these routes provide "
                f"{_type_name(provided)}"
            )

    def handler(self, endpoint: RpcAnyEndpoint) -> Callable[..., Awaitable[None]]:
        async def handler(websocket: WebSocket, context: Any = None) -> None:
            values = await self.serving_context(websocket, endpoint, context)
            options = self.serve_options(endpoint, websocket, values)
            await serve_websocket(endpoint, websocket, options)

        parameters = [
            inspect.Parameter(
                "websocket",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                annotation=WebSocket,
            ),
            *self.context_parameters("context"),
        ]
        handler.__dict__["__signature__"] = inspect.Signature(parameters)
        return handler

    async def serving_context(
        self,
        websocket: WebSocket,
        endpoint: RpcAnyEndpoint,
        context: dict[type, object] | None,
    ) -> Mapping[type, object] | None:
        provided = self.context.provided
        declared = endpoint.context
        if context is not None and declared is not None and provided is not None:
            context[declared] = context[provided]
        admission: Admission | None = websocket.scope.pop(ADMISSION, None)
        if admission is not None:
            await admission.finish()
        elif not (isinstance(endpoint, RpcEndpoint) and rpc_identities(endpoint)):
            return context
        identities = identity_scope(websocket)
        return {**(context or {}), **identities.values(), IdentityScope: identities}

    @asynccontextmanager
    async def gate_admission(
        self, websocket: WebSocket, errors: Sequence[AnyError]
    ) -> AsyncGenerator[None]:
        contracts = rejecting_contracts(errors, "Router gates")
        rejections = chain_rejections(
            self.defaults.rejections, contract_rejections(contracts)
        )
        catch = asynccontextmanager(reject_failures(rejections))
        async with catch(websocket):
            if ADMISSION in websocket.scope:
                yield
                return
            async with AsyncExitStack() as stack:
                resolver = await stack.enter_async_context(
                    self.resolution.preparation_scope(websocket)
                )
                websocket.scope[ADMISSION] = Admission(
                    resolver.resolve, stack, identity_scope(websocket)
                )
                try:
                    yield
                finally:
                    websocket.scope.pop(ADMISSION, None)


def router_handlers(
    definition: DefinitionOptions,
    defaults: ServeOptions,
    *,
    resolver: RpcResolverLike | FastApiResolver | None,
    context: Callable[..., Awaitable[Any]] | None,
    hooks: Sequence[Callable[..., Any]],
) -> RouterHandlers:
    service = RpcDefinition(**definition)
    resolved = resolution(resolver)
    rejections = chain_rejections(
        defaults.rejections, contract_rejections(service.rejects)
    )
    return RouterHandlers(
        service,
        resolved,
        router_context(context, hooks, resolved),
        replace(defaults, rejections=rejections),
    )


def rpc_identities(endpoint: RpcEndpoint[Any]) -> frozenset[type]:
    pending = list(endpoint.namespaces)
    found: set[type] = set()
    while pending:
        namespace = pending.pop()
        pending.extend(namespace.children)
        for method in namespace.routes:
            found.update(
                step.identity for step in method.gates if step.identity is not None
            )
        for stream in namespace.subscriptions:
            found.update(
                gate.step.identity
                for gate in stream.gates
                if gate.step.identity is not None
            )
    return frozenset(found)


def _type_name(value: type[Any] | None) -> str:
    return "none" if value is None else value.__name__
