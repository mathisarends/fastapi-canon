from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from dishka import AsyncContainer
from fastapi import FastAPI

from fastapi_canon.composition import Worker, open_worker, request_scope
from fastapi_canon.errors import CanonStateError, ContainerUnavailableError
from fastapi_canon.routing import GateValues, bind_gate_values

_RUNNING = "_fastapi_canon_running"


class Services(Protocol):
    """The services of a running application."""

    async def get[ServiceT](self, service: type[ServiceT]) -> ServiceT:
        """Return the service from the current scope."""

    def request(self, *values: object) -> AbstractAsyncContextManager[Services]:
        """Open a REQUEST scope that supplies the values of gates."""


@asynccontextmanager
async def running(app: FastAPI | Worker) -> AsyncGenerator[Services]:
    if isinstance(app, Worker):
        async with open_worker(app) as services:
            yield _ScopedServices(services, services)
        return
    if getattr(app.state, _RUNNING, False):
        raise CanonStateError(
            "The application is already running. Use the services of the open "
            "running() block or build a second application."
        )
    setattr(app.state, _RUNNING, True)
    try:
        async with app.router.lifespan_context(app):
            container = getattr(app.state, "dishka_container", None)
            yield _ScopedServices(container, container)
    finally:
        setattr(app.state, _RUNNING, False)


@dataclass(frozen=True, slots=True)
class _ScopedServices(Services):
    app: AsyncContainer | None
    scope: AsyncContainer | None
    values: GateValues | None = None

    async def get[ServiceT](self, service: type[ServiceT]) -> ServiceT:
        value = await _container(self.scope).get(service)
        return bind_gate_values(value, self.values)

    @asynccontextmanager
    async def request(self, *values: object) -> AsyncGenerator[Services]:
        app = _container(self.app)
        async with request_scope(app, values) as (scope, supplied):
            yield _ScopedServices(app, scope, supplied)


def _container(container: AsyncContainer | None) -> AsyncContainer:
    if container is None:
        raise ContainerUnavailableError(
            "The application has no services. Build it with "
            "Application(...).build(app) and add providers to a Feature."
        )
    return container
