from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from fastapi import APIRouter
from fastapi.params import Depends

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError

from .gates import access_steps
from .http import HttpRouter
from .mcp_routes import McpOperation
from .steps import PUBLIC, GateStep


@dataclass(frozen=True, slots=True, eq=False)
class McpGroup:
    router: HttpRouter
    ancestors: tuple[APIRouter, ...]
    gates: tuple[GateStep, ...]
    raises: tuple[AnyError, ...]

    @property
    def namespace(self) -> str | None:
        return self.router.namespace

    @property
    def operations(self) -> tuple[McpOperation, ...]:
        return self.router.mcp.operations

    def steps(self, operation: McpOperation) -> tuple[GateStep, ...]:
        return access_steps((*self.gates, *operation.gates), operation=operation.label)

    def dependencies(self, operation: McpOperation) -> tuple[Depends, ...]:
        return tuple(step.dependency for step in self.steps(operation))

    def public(self, operation: McpOperation) -> bool:
        return PUBLIC in (*self.gates, *operation.gates)


def declares_mcp(routers: Iterable[APIRouter]) -> bool:
    return next(mcp_namespaces(routers), None) is not None


def mcp_namespaces(routers: Iterable[APIRouter]) -> Iterator[str]:
    for router in _descendants(routers):
        if isinstance(router, HttpRouter) and router.mcp.operations:
            yield (router.namespace or "").replace(".", "_")


def mcp_groups(routers: Iterable[APIRouter]) -> Iterator[McpGroup]:
    for router in routers:
        yield from _groups(router, (), gates=(), raises=())


def _groups(
    router: APIRouter,
    ancestors: tuple[APIRouter, ...],
    *,
    gates: tuple[GateStep, ...],
    raises: tuple[AnyError, ...],
) -> Iterator[McpGroup]:
    ancestors = (*ancestors, router)
    entries: list[McpGroup] = []
    if isinstance(router, HttpRouter):
        gates = (*gates, *router.gate_steps)
        raises = (*raises, *router.raises)
        guarded = bool(router.declared_dependencies)
        if router.mcp.operations:
            entries.append(McpGroup(router, ancestors, gates, raises))
    else:
        guarded = bool(router.dependencies)
    for child in _included(router):
        entries.extend(_groups(child, ancestors, gates=gates, raises=raises))
    if entries and guarded:
        names: list[str] = []
        for entry in entries:
            names.extend(operation.name for operation in entry.operations)
        raise ConfigurationError(
            f"Router dependencies do not run for MCP operations "
            f"{', '.join(names)}. Use requires= on the router."
        )
    yield from entries


def _descendants(routers: Iterable[APIRouter]) -> Iterator[APIRouter]:
    for router in routers:
        yield router
        yield from _descendants(_included(router))


def _included(router: APIRouter) -> list[APIRouter]:
    return [
        child
        for route in router.routes
        if isinstance(child := getattr(route, "original_router", None), APIRouter)
    ]
