import inspect
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from dishka import AsyncContainer
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from fastapi.params import Depends as Dependency
from pydantic import TypeAdapter
from starlette.routing import WebSocketRoute, compile_path

from fastapi_canon.error import AnyError, ErrorRegistry
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationRoute,
    RouteContext,
    attach_route,
)
from fastapi_canon.integrations.webrtc.admission import (
    admission,
    check_session,
    credential_deadline,
    finish_admission,
    resolver_after_gates,
    router_admission,
)
from fastapi_canon.integrations.webrtc.contract import MountedSession
from fastapi_canon.integrations.webrtc.peer import Peer
from fastapi_canon.integrations.webrtc.signaling import (
    Direction,
    Hello,
    IceServer,
    Offerer,
    serve,
)
from fastapi_canon.routing.declarations import normalize_raises
from fastapi_canon.routing.gates import Requirements, gate_requirements
from fastapi_canon.routing.traversal import iter_contract_routes

type _Servers = Sequence[IceServer]
type _Source = Callable[..., _Servers | Awaitable[_Servers]]
type _Factory = Callable[..., AsyncIterator[Peer]]
_DIRECTION = TypeAdapter(Direction)
_OFFERER = TypeAdapter(Offerer)


@dataclass(frozen=True, slots=True, kw_only=True)
class WebRTC(Integration):
    auto_enable: ClassVar[bool] = True
    ice_servers: _Servers | _Source = ()
    connection_timeout_seconds: float = 10

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.connection_timeout_seconds)
            or self.connection_timeout_seconds <= 0
        ):
            raise FeatureConfigurationError(
                "WebRTC requires a finite positive connection timeout"
            )
        if not callable(self.ice_servers):
            object.__setattr__(self, "ice_servers", _static_servers(self.ice_servers))

    def prepare(self, context: IntegrationContext) -> Installer:
        paths = {
            _path_key(path)
            for router in (context.app.router, *context.routers)
            for path, route in iter_contract_routes(router.routes)
            if isinstance(getattr(route, "original_route", route), WebSocketRoute)
        }
        root = context.root_router or APIRouter()
        router = APIRouter(prefix=root.prefix)
        for feature, part in context.parts:
            if not isinstance(part, Session):
                raise FeatureConfigurationError("WebRTC requires a @webrtc declaration")
            path = root.prefix + part.path
            key = _path_key(path)
            if key in paths:
                raise FeatureConfigurationError(f"Duplicate WebSocket path: {path}")
            paths.add(key)
            _mount(router, part, self, feature=feature, inherited=root.dependencies)

        def install(app: FastAPI, container: AsyncContainer | None) -> None:
            app.include_router(router)

        return Installer(install)


@dataclass(frozen=True, slots=True)
class Session(IntegrationRoute):
    integration: ClassVar[type[Integration]] = WebRTC
    path: str
    factory: _Factory
    dependencies: tuple[Dependency, ...]
    errors: ErrorRegistry
    offerer: Offerer
    audio: Direction
    video: Direction

    def check(self, context: RouteContext) -> None:
        options = context.integration
        source = options.ice_servers if isinstance(options, WebRTC) else None
        check_session(context, self.factory, source if callable(source) else None)


def webrtc(
    path: str,
    *,
    audio: Direction = "inactive",
    video: Direction = "inactive",
    offerer: Offerer = "peer",
    requires: Requirements = (),
    raises: Sequence[AnyError] = (),
) -> Callable[[_Factory], Session]:
    if not path.startswith("/"):
        raise FeatureConfigurationError("A WebRTC session path must start with /")
    gates = gate_requirements(requires, path=path)
    declared = normalize_raises(raises, parameter="raises")
    errors = ErrorRegistry(errors=(*gates.raises, *declared))

    def decorate(factory: _Factory) -> Session:
        if not inspect.isasyncgenfunction(factory):
            raise FeatureConfigurationError(
                "A WebRTC session must yield one Peer from an async generator"
            )
        return Session(
            path,
            factory,
            gates.dependencies,
            errors,
            _OFFERER.validate_python(offerer),
            _DIRECTION.validate_python(audio),
            _DIRECTION.validate_python(video),
        )

    return decorate


def _mount(
    router: APIRouter,
    part: Session,
    options: WebRTC,
    *,
    feature: str,
    inherited: Sequence[Dependency],
) -> None:
    async def static_servers() -> _Servers:
        servers = options.ice_servers
        assert not callable(servers)
        return servers

    source = options.ice_servers if callable(options.ice_servers) else static_servers
    path = router.prefix + part.path
    issue_servers = resolver_after_gates(path, source)
    open_peer = resolver_after_gates(path, part.factory)

    async def endpoint(socket: WebSocket) -> None:
        servers = await issue_servers(socket)
        await finish_admission(socket)
        peer = await open_peer(socket)
        hello = Hello(
            offerer=part.offerer,
            audio=part.audio,
            video=part.video,
            ice_servers=servers,
        )
        await serve(
            socket,
            peer,
            hello,
            timeout_seconds=options.connection_timeout_seconds,
            expires_at=credential_deadline(socket),
        )

    endpoint.__dict__["__canon_admission__"] = router_admission
    attach_route(
        endpoint,
        MountedSession(
            feature=feature,
            factory=part.factory,
            offerer=part.offerer,
            audio=part.audio,
            video=part.video,
            connection_timeout_seconds=options.connection_timeout_seconds,
        ),
    )
    router.add_api_websocket_route(
        part.path,
        endpoint,
        name=part.factory.__name__,
        dependencies=[
            Depends(admission(ErrorRegistry(errors=()))),
            *inherited,
            Depends(admission(part.errors)),
            *part.dependencies,
        ],
    )


def _path_key(path: str) -> str:
    _, template, _ = compile_path(path)
    return re.sub(r"\{[^}]+\}", "{}", template)


def _static_servers(servers: _Servers) -> tuple[IceServer, ...]:
    values = tuple(servers)
    if not all(isinstance(server, IceServer) for server in values):
        raise FeatureConfigurationError(
            "ice_servers requires IceServer values or a provider"
        )
    return values
