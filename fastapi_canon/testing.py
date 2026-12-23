from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from dishka import AsyncContainer
from fastapi import FastAPI

from .composition import request_scope
from .errors import ContainerUnavailableError
from .routing import GateValues, bind_gate_values


class Services:
    def __init__(
        self,
        app: AsyncContainer | None,
        scope: AsyncContainer | None = None,
        values: GateValues | None = None,
    ) -> None:
        self._app = app
        self._scope = app if scope is None else scope
        self._values = values

    async def get[ServiceT](
        self, service: type[ServiceT], *, component: str = ""
    ) -> ServiceT:
        value = await _container(self._scope).get(service, component=component)
        return bind_gate_values(value, self._values)

    @asynccontextmanager
    async def request(self, *values: object) -> AsyncGenerator[Services]:
        app = _container(self._app)
        async with request_scope(app, values) as (scope, supplied):
            yield Services(app, scope, supplied)


@asynccontextmanager
async def running(app: FastAPI) -> AsyncGenerator[Services]:
    async with app.router.lifespan_context(app):
        yield Services(getattr(app.state, "dishka_container", None))


def _container(container: AsyncContainer | None) -> AsyncContainer:
    if container is None:
        raise ContainerUnavailableError(
            "The application has no services. Build it with "
            "Composition(...).build(app) and add providers to a Feature."
        )
    return container
