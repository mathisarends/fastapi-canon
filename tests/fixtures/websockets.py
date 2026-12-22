from collections.abc import Awaitable, Callable, Sequence
from typing import Any, cast

from dishka import Provider, Scope
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from fastapi_canon import Composition, Feature, Router
from fastapi_canon.websockets import (
    Limits,
    RpcDrain,
    RpcEndpoint,
    RpcMiddlewareLike,
    RpcServer,
    WebSocketNamespace,
)
from fastapi_canon.websockets.adapters import RouterMount, mount_endpoint
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.namespace import declare_socket


class Services:
    def __init__(self, *values: object) -> None:
        self._values = {type(value): value for value in values}

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        return cast(DependencyT, self._values[dependency])


def router_for(
    definition: RpcDefinition, *, context: Callable[..., Awaitable[Any]] | None = None
) -> Router:
    router = Router()
    for endpoint in definition.endpoints:
        mount = RouterMount.declare(
            router,
            endpoint.path,
            requires=(),
            raises=() if isinstance(endpoint, RpcEndpoint) else endpoint.raises,
            dependencies=(),
            name=endpoint.name,
            context=context,
        )
        mount_endpoint(router, endpoint, mount)
    return router


def app_with(
    *routers: APIRouter,
    services: Sequence[object] = (),
    providers: Sequence[Provider] = (),
) -> FastAPI:
    provider = Provider(scope=Scope.APP)
    for service in services:
        provider.provide(_constant(service), provides=type(service))
    feature = Feature(
        name="websockets", routers=routers, providers=[provider, *providers]
    )
    return Composition(features=[feature]).build(FastAPI(title="WebSockets"))


def app_for(
    definition: RpcDefinition,
    *services: object,
    context: Callable[..., Awaitable[Any]] | None = None,
    providers: Sequence[Provider] = (),
) -> FastAPI:
    router = router_for(definition, context=context)
    return app_with(router, services=services, providers=providers)


async def drain_of(app: FastAPI) -> RpcDrain:
    return await app.state.dishka_container.get(RpcDrain)


def provided(source: Callable[..., Any], *, scope: Scope = Scope.REQUEST) -> Provider:
    provider = Provider(scope=scope)
    provider.provide(source)
    return provider


def server_for(
    namespace: WebSocketNamespace,
    *services: object,
    resolver: Any = None,
    limits: Limits | None = None,
    middleware: Sequence[RpcMiddlewareLike] = (),
) -> RpcServer:
    return RpcServer.from_protocol(
        namespace.freeze(),
        resolver=Services(*services) if resolver is None else resolver,
        limits=limits,
        middleware=middleware,
    )


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
    )


def socket_of[Handler: Callable[..., Any]](
    channel: WebSocketNamespace, name: str | None = None, /, **options: Any
) -> Callable[[Handler], Handler]:
    def decorate(handler: Handler) -> Handler:
        declare_socket(channel, handler, name=name, **options)
        return handler

    return decorate


def _constant(value: object) -> Callable[[], object]:
    def provide() -> object:
        return value

    return provide
