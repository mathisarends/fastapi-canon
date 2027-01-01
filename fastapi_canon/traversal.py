from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace
from typing import Any

from fastapi import APIRouter
from fastapi.routing import (
    APIRoute,
    _effective_route_context_var,  # noqa: PLC2701 -- FastAPI exposes the effective dependency graph to route hooks through this context.
    iter_route_contexts,
)
from starlette.routing import BaseRoute, Mount
from starlette.types import Scope

from .dependency_graph import DependencyNode


def iter_contract_routes(
    routes: Sequence[BaseRoute], *, prefix: str = "", include_mounts: bool = True
) -> Iterator[tuple[str, Any]]:
    contexts: Iterable[Any] = iter_route_contexts(routes)
    for route in contexts:
        original = getattr(route, "original_route", route)
        if isinstance(original, Mount):
            if include_mounts:
                yield from iter_contract_routes(
                    route.routes, prefix=prefix + route.path
                )
            continue
        path = getattr(route, "path_format", None) or getattr(route, "path", None)
        if path is not None:
            yield prefix + path, route


def iter_contract_mounts(
    routes: Sequence[BaseRoute],
) -> Iterator[tuple[str, Any]]:
    contexts: Iterable[Any] = iter_route_contexts(routes)
    for route in contexts:
        original = getattr(route, "original_route", route)
        if isinstance(original, Mount):
            yield route.path, original.app


def included_router(route: object) -> APIRouter | None:
    child = getattr(route, "original_router", None)
    return child if isinstance(child, APIRouter) else None


def reincluded(route: Any, router: APIRouter) -> Any:
    context = replace(route.include_context, included_router=router)
    return type(route)(original_router=router, include_context=context)


def route_node(route: object) -> DependencyNode | None:
    dependant = getattr(route, "dependant", None)
    return None if dependant is None else DependencyNode(dependant)


def matched_route(scope: Scope) -> Any | None:
    context = scope.get("fastapi", {}).get("effective_route_context")
    return context if getattr(context, "path_format", None) else scope.get("route")


def included_route(route: APIRoute) -> Any:
    context = _effective_route_context_var.get()
    if context is not None and context.original_route is route:
        return context
    return route
