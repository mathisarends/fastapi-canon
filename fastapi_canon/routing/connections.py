from collections.abc import Iterator, Mapping, Sequence
from typing import NamedTuple

from fastapi import APIRouter

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import WebSocketSettings, attached_route
from fastapi_canon.traversal import iter_contract_routes
from fastapi_canon.websockets.adapters import RouterOperations, mount_websocket
from fastapi_canon.websockets.namespace import WebSocket
from fastapi_canon.websockets.routes import RegisteredRoute

from .gates import GateStep
from .websocket_router import WebSocketRouter, canon_routers


class SharedConnection(NamedTuple):
    router: APIRouter
    owners: Mapping[str, str]


def mount_router_websockets(routers: Sequence[APIRouter]) -> None:
    for router, _ in canon_routers(routers):
        _mount_owned(router, raises=())


def shared_websocket(
    features: Sequence[tuple[str, Sequence[APIRouter]]],
    settings: WebSocketSettings | None,
) -> SharedConnection | None:
    endpoint = _shared_endpoint(settings)
    operations: list[RouterOperations] = []
    owners: dict[str, str] = {}
    for feature, routers in features:
        for router, guarded in canon_routers(routers):
            for entry in _operations(router, guarded, gates=(), raises=()):
                operations.append(entry)
                owners.update(dict.fromkeys(entry.names, feature))
    if not operations:
        return None
    router = WebSocketRouter()
    registries = mount_websocket(router, endpoint, operations)
    router.mounted_websocket(registries)
    for _, route in iter_contract_routes(router.routes):
        declared = attached_route(getattr(route, "endpoint", None))
        if isinstance(declared, RegisteredRoute):
            declared.operation_owners = owners
    return SharedConnection(router, owners)


def _shared_endpoint(settings: WebSocketSettings | None) -> WebSocket:
    if settings is None:
        return WebSocket()
    if not isinstance(settings, WebSocket):
        raise FeatureConfigurationError("websocket must be a WebSocket or None")
    if settings.connection == "dedicated":
        raise FeatureConfigurationError(
            "The application WebSocket is shared; declare a dedicated WebSocket on "
            "the router that owns its operations"
        )
    return settings


def _mount_owned(router: WebSocketRouter, *, raises: tuple[AnyError, ...]) -> None:
    gated = router.gate_errors
    raises = (*raises, *(error for error in router.raises if error not in gated))
    _mount(router, raises)
    for child, _ in router.websocket_children:
        _mount_owned(child, raises=raises)


def _mount(owner: WebSocketRouter, inherited: tuple[AnyError, ...]) -> None:
    socket = owner.owned_websocket
    if socket is None or owner.websocket_mounted:
        return
    operations: list[RouterOperations] = []
    declared = owner.websocket_operations
    if socket.connection == "dedicated" or (declared and declared.declared):
        operations.append(RouterOperations(owner.ws.group, (), inherited))
    for child, guarded in owner.websocket_children:
        operations.extend(_operations(child, guarded, gates=(), raises=inherited))
    owner.mounted_websocket(mount_websocket(owner, socket, operations))


def _operations(
    router: WebSocketRouter,
    guarded: bool,
    *,
    gates: tuple[GateStep, ...],
    raises: tuple[AnyError, ...],
) -> Iterator[RouterOperations]:
    if router.owned_websocket is not None:
        return
    gates = (*gates, *router.gate_steps)
    raises = (*raises, *router.raises)
    declared = router.websocket_operations
    entries: list[RouterOperations] = []
    if declared is not None and declared.declared:
        entries.append(RouterOperations(declared.group, gates, raises))
    guarded = guarded or bool(router.declared_dependencies)
    for child, dependencies in router.websocket_children:
        entries.extend(
            _operations(child, guarded or dependencies, gates=gates, raises=raises)
        )
    if entries and guarded:
        names: list[str] = []
        for entry in entries:
            names.extend(entry.names)
        raise ConfigurationError(
            f"Router dependencies do not run for WebSocket operations "
            f"{', '.join(names)}. Use requires= or declare websocket= on the router."
        )
    yield from entries
