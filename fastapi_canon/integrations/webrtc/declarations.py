import inspect
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI, WebSocket
from fastapi.params import Depends as Dependency
from pydantic import TypeAdapter
from starlette.routing import WebSocketRoute, compile_path

from fastapi_canon.error import AnyError, ErrorRegistry
from fastapi_canon.error.contributions import RegistryContributions
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationRoute,
    RouteContext,
    WebRtcIntegration,
    WebRtcPart,
    attach_route,
)
from fastapi_canon.routing import (
    Requirements,
    admission_requirements,
    admission_scope,
    finish_admission,
)
from fastapi_canon.traversal import iter_contract_routes

from .admission import (
    accept_peer,
    check_session,
    credential_deadline,
    opening,
    resolver_after_gates,
)
from .contract import MountedSession
from .peer import Peer
from .signaling import (
    Direction,
    Hello,
    IceServer,
    Offerer,
    serve,
)

type _Servers = Sequence[IceServer]
type _Source = Callable[..., _Servers | Awaitable[_Servers]]
type _Factory = Callable[..., AsyncIterator[Peer]]
_DIRECTION_ADAPTER = TypeAdapter(Direction)
_OFFERER_ADAPTER = TypeAdapter(Offerer)


@dataclass(frozen=True, slots=True, kw_only=True)
class WebRTC(WebRtcIntegration):
    auto_enable: ClassVar[bool] = True
    ice_servers: _Servers | _Source = ()
    connection_timeout_seconds: float = 10

    def __post_init__(self) -> None:
        _validate_timeout(self.connection_timeout_seconds)
        object.__setattr__(self, "ice_servers", _ice_servers(self.ice_servers))

    def prepare(self, context: IntegrationContext) -> Installer:
        paths: set[str] = set()
        for declared in (context.app.router, *context.routers):
            paths.update(_websocket_paths(declared))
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
class Session(IntegrationRoute, WebRtcPart):
    integration: ClassVar[type[Integration]] = WebRTC
    path: str
    factory: _Factory
    dependencies: tuple[Dependency, ...]
    error_registries: RegistryContributions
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
    gates = admission_requirements(requires, path=path, inherited=(), raises=raises)

    def decorate(factory: _Factory) -> Session:
        if not inspect.isasyncgenfunction(factory):
            raise FeatureConfigurationError(
                "A WebRTC session must yield one Peer from an async generator"
            )
        return Session(
            path,
            factory,
            gates.dependencies,
            (ErrorRegistry(errors=gates.raises),) if gates.raises else (),
            _OFFERER_ADAPTER.validate_python(offerer),
            _DIRECTION_ADAPTER.validate_python(audio),
            _DIRECTION_ADAPTER.validate_python(video),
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
        async with opening(options.connection_timeout_seconds) as connect_by:
            servers = await issue_servers(socket)
            await finish_admission(socket)
            credential_deadline(socket)
            hello = Hello(
                offerer=part.offerer,
                audio=part.audio,
                video=part.video,
                ice_servers=servers,
            )
            peer = await open_peer(socket)
            expires_at = await accept_peer(socket, peer, hello)
        await serve(
            socket,
            peer,
            hello,
            connect_by=connect_by,
            timeout_seconds=options.connection_timeout_seconds,
            expires_at=expires_at,
        )

    endpoint.__dict__["__canon_admission__"] = admission_scope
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
        dependencies=[part.dependencies[0], *inherited, *part.dependencies[1:]],
    )


def _path_key(path: str) -> str:
    _, template, _ = compile_path(path)
    return re.sub(r"\{[^}]+\}", "{}", template)


def _websocket_paths(router: APIRouter) -> set[str]:
    return {
        _path_key(path)
        for path, route in iter_contract_routes(router.routes)
        if isinstance(getattr(route, "original_route", route), WebSocketRoute)
    }


def _validate_timeout(seconds: float) -> None:
    if not math.isfinite(seconds) or seconds <= 0:
        raise FeatureConfigurationError(
            "WebRTC requires a finite positive connection timeout"
        )


def _ice_servers(servers: _Servers | _Source) -> _Servers | _Source:
    if callable(servers):
        return servers
    return _static_servers(servers)


def _static_servers(servers: _Servers) -> tuple[IceServer, ...]:
    values = tuple(servers)
    if not all(isinstance(server, IceServer) for server in values):
        raise FeatureConfigurationError(
            "ice_servers requires IceServer values or a provider"
        )
    return values
