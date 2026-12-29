from collections.abc import Iterable, Sequence
from itertools import chain

from fastapi import APIRouter

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.websockets.endpoints import ENDPOINT_ATTRIBUTE, MethodEndpoint

from .configuration import CompositionConfig
from .operations import declared_endpoint, http_routes, websocket_routes


def check_references(composition: CompositionConfig, *routers: APIRouter) -> None:
    config = composition.logging
    assert config is not None
    references = [
        item for item in config.requests.exclude_success if not isinstance(item, str)
    ]
    if references:
        probes = chain.from_iterable(worker.routers for worker in composition.workers)
        _check("requests", references, _endpoints((*routers, *probes)))
    if config.jobs.exclude_success:
        groups = [*composition.background]
        for worker in composition.workers:
            groups.extend(worker.background)
        _check(
            "jobs",
            config.jobs.exclude_success,
            chain.from_iterable(group._registered_handlers() for group in groups),
        )


def _endpoints(routers: Sequence[APIRouter]) -> Iterable[object]:
    for router in routers:
        for route in http_routes(router):
            for _ in route.methods:
                yield declared_endpoint(route)
        for _, connection in websocket_routes(router):
            endpoint = getattr(connection.endpoint, ENDPOINT_ATTRIBUTE, None)
            if (
                isinstance(endpoint, MethodEndpoint)
                and endpoint.declaration is not None
            ):
                yield endpoint.declaration


def _check(
    section: str, references: Sequence[object], targets: Iterable[object]
) -> None:
    installed = tuple(targets)
    for index, reference in enumerate(references):
        count = sum(reference is target for target in installed)
        if count != 1:
            name = getattr(reference, "__qualname__", type(reference).__qualname__)
            raise FeatureConfigurationError(
                f"{section}.exclude_success[{index}] {name} matches {count} targets"
            )
