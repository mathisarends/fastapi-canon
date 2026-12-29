from collections.abc import Callable, Sequence
from typing import Any, cast

from dishka import Provider, Scope
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from fastapi_canon import Composition, Feature, Gate, Router, WebSocket, public
from fastapi_canon.websockets import Drain
from fastapi_canon.websockets.adapters import RouterMount, mount_endpoint
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.endpoints import MethodEndpoint


class Services:
    def __init__(self, *values: object) -> None:
        self._values = {type(value): value for value in values}

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        return cast(DependencyT, self._values[dependency])


def router_for(
    definition: ServiceDefinition, *, requires: Gate | Sequence[Gate] = ()
) -> Router:
    router = Router(requires=public)
    for endpoint in definition.endpoints:
        mount = RouterMount.declare(
            router,
            endpoint.path,
            requires=requires,
            raises=() if isinstance(endpoint, MethodEndpoint) else endpoint.raises,
            name=endpoint.name,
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
    return Composition(features=[feature], websocket=WebSocket(requires=public)).build(
        FastAPI(title="WebSockets")
    )


def app_for(
    definition: ServiceDefinition,
    *services: object,
    requires: Gate | Sequence[Gate] = (),
    providers: Sequence[Provider] = (),
) -> FastAPI:
    router = router_for(definition, requires=requires)
    return app_with(router, services=services, providers=providers)


async def drain_of(app: FastAPI) -> Drain:
    return await app.state.dishka_container.get(Drain)


def provided(source: Callable[..., Any], *, scope: Scope = Scope.REQUEST) -> Provider:
    provider = Provider(scope=scope)
    provider.provide(source)
    return provider


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
    )


def _constant(value: object) -> Callable[[], object]:
    def provide() -> object:
        return value

    return provide
