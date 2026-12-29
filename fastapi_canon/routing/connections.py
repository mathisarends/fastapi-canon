from collections.abc import Iterator, Mapping, Sequence
from typing import NamedTuple

from fastapi import APIRouter

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import attached_route
from fastapi_canon.traversal import iter_contract_routes
from fastapi_canon.websockets.adapters import RouterOperations, mount_websocket
from fastapi_canon.websockets.routes import RegisteredRoute
from fastapi_canon.websockets.websocket import WebSocket

from .access import Access
from .gates import GateStep
from .websocket_router import WebSocketRouter, canon_routers, websocket_bindings


class SharedConnection(NamedTuple):
    router: APIRouter
    owners: Mapping[str, str]


def mount_router_websockets(routers: Sequence[APIRouter]) -> None:
    for router, _ in canon_routers(routers):
        _mount_owned(router)


def shared_websocket(
    features: Sequence[tuple[str, Sequence[APIRouter]]],
    settings: WebSocket | None,
) -> SharedConnection | None:
    endpoint = _shared_endpoint(settings)
    operations: list[RouterOperations] = []
    owners: dict[str, str] = {}
    for feature, routers in features:
        for router, guarded in canon_routers(routers):
            for entry in _operations(
                router, guarded=guarded, gates=(), raises=(), access=Access.MISSING
            ):
                operations.append(entry)
                owners.update(dict.fromkeys(entry.names, feature))
    if not operations:
        return None
    router = WebSocketRouter()
    registries = mount_websocket(router, endpoint, operations)
    websocket_bindings(router).register(registries)
    for _, route in iter_contract_routes(router.routes):
        declared = attached_route(getattr(route, "endpoint", None))
        if isinstance(declared, RegisteredRoute):
            declared.operation_owners = owners
    return SharedConnection(router, owners)


def _shared_endpoint(settings: object) -> WebSocket:
    if settings is None:
        return WebSocket()
    if not isinstance(settings, WebSocket):
        raise FeatureConfigurationError("websocket must be a WebSocket or None")
    if settings.session:
        raise FeatureConfigurationError(
            "All routers share the application connection. To use session=True, give "
            "one router its own connection with "
            "Router(namespace=..., websocket=WebSocket(path, session=True))"
        )
    return settings


def _mount_owned(router: WebSocketRouter) -> None:
    _mount(router)
    for child, _ in websocket_bindings(router).children:
        _mount_owned(child)


def _mount(owner: WebSocketRouter) -> None:
    inherited = owner.declared_raises
    bindings = websocket_bindings(owner)
    socket = bindings.owned
    if socket is None or bindings.mounted:
        return
    operations: list[RouterOperations] = []
    if socket.session or bindings.has_operations:
        operations.append(
            RouterOperations(bindings.group, (), inherited, Access.MISSING)
        )
    for child, guarded in bindings.children:
        operations.extend(
            _operations(
                child,
                guarded=guarded,
                gates=(),
                raises=inherited,
                access=Access.MISSING,
            )
        )
    bindings.register(mount_websocket(owner, socket, operations))


def _operations(
    router: WebSocketRouter,
    *,
    guarded: bool,
    gates: tuple[GateStep, ...],
    access: Access,
    raises: tuple[AnyError, ...],
) -> Iterator[RouterOperations]:
    bindings = websocket_bindings(router)
    if bindings.owned is not None:
        return
    gates = (*gates, *router.gate_steps)
    access = access.then(router.access)
    raises = (*raises, *router.raises)
    entries: list[RouterOperations] = []
    if bindings.has_operations:
        entries.append(RouterOperations(bindings.group, gates, raises, access))
    guarded = guarded or bool(router.declared_dependencies)
    for child, dependencies in bindings.children:
        entries.extend(
            _operations(
                child,
                guarded=guarded or dependencies,
                gates=gates,
                raises=raises,
                access=access,
            )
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
