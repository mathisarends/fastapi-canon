import inspect
import math
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, ClassVar, Self

from dishka import AsyncContainer
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from pydantic import TypeAdapter, ValidationError
from starlette.routing import WebSocketRoute, compile_path

from fastapi_canon.diagnostics import ErrorInfo, OperationInfo
from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationRoute,
    RouteContext,
    WebRTCIntegration,
    attach_route,
)
from fastapi_canon.routing import (
    HttpRouter,
    Requirements,
    RouteDependency,
    admission_requirements,
    finish_admission,
    gate_names,
    input_validator,
    is_public,
)
from fastapi_canon.traversal import iter_contract_routes

from .admission import (
    accept_peer,
    check_session,
    credential_deadline,
    negotiation_deadline,
    opening,
    select_protocol,
    session_check_name,
)
from .contract import MountedSession, PeerFactory, session_errors, session_name
from .lifetime import serve
from .peer import Peer
from .signaling import (
    Direction,
    Hello,
    IceServer,
    Offerer,
)

type _Servers = Sequence[IceServer]
type _Source = Callable[..., _Servers | Awaitable[_Servers]]
_OFFERER_ADAPTER = TypeAdapter(Offerer)


@dataclass(frozen=True, slots=True, kw_only=True)
class WebRTC(WebRTCIntegration):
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
        router = APIRouter()
        operations: list[OperationInfo] = []
        names: set[str] = set()
        for feature, part in context.parts:
            if not isinstance(part, Session):
                raise FeatureConfigurationError(
                    "Use @router.webrtc(path) to declare a session"
                )
            part = part.inherit(
                root.prefix,
                root.dependencies,
                root.raises if isinstance(root, HttpRouter) else (),
            )
            path = part.path
            key = _path_key(path)
            if key in paths:
                raise FeatureConfigurationError(f"Duplicate WebSocket path: {path}")
            paths.add(key)
            if part.name in names:
                raise FeatureConfigurationError(
                    f"Duplicate WebRTC session name: {part.name}"
                )
            names.add(part.name)
            operations.append(part.describe(feature))
            _mount(router, part, self, feature=feature)

        def install(app: FastAPI, _container: AsyncContainer | None) -> None:
            app.include_router(router)

        return Installer(install, websocket_operations=tuple(operations))


@dataclass(frozen=True, slots=True)
class Session(IntegrationRoute):
    integration: ClassVar[type[Integration]] = WebRTC
    path: str
    name: str
    factory: PeerFactory
    dependencies: tuple[RouteDependency, ...]
    raises: tuple[AnyError, ...]
    offerer: Offerer
    renegotiation: bool
    audio: Direction
    video: Direction

    @property
    def error_registries(self) -> tuple[ErrorRegistry, ...]:
        return (ErrorRegistry(errors=self.raises),) if self.raises else ()

    def inherit(
        self,
        prefix: str,
        dependencies: Sequence[RouteDependency],
        raises: Sequence[AnyError],
        *,
        namespace: str | None = None,
    ) -> Self:
        errors = tuple(dict.fromkeys((*raises, *self.raises)))
        admission = admission_requirements(
            (), path=prefix + self.path, inherited=errors
        )
        return replace(
            self,
            name=f"{namespace}.{self.name}" if namespace else self.name,
            path=prefix + self.path,
            dependencies=(
                *admission.dependencies,
                *dependencies,
                *self.dependencies[1:],
            ),
            raises=errors,
        )

    def describe(self, feature: str) -> OperationInfo:
        return OperationInfo(
            feature_name=feature,
            operation_id=self.name,
            path=self.path,
            methods=("WEBSOCKET",),
            gates=gate_names(self.dependencies),
            errors=tuple(
                ErrorInfo(e.code, e.type, e.status, "webrtc", e.title)
                for e in self.raises
            ),
            public=is_public(self.dependencies),
        )

    def provider_checks(self, feature: str, path: str) -> tuple[str, ...]:
        return (session_check_name(feature, path),)

    def check(self, context: RouteContext) -> None:
        options = context.integration
        source = options.ice_servers if isinstance(options, WebRTC) else None
        check_session(context, self.factory, source if callable(source) else None)


def declare_session(
    router: HttpRouter,
    path: str,
    factory: PeerFactory,
    *,
    name: str | None,
    audio: Direction,
    video: Direction,
    offerer: Offerer,
    renegotiation: bool,
    requires: Requirements,
    raises: Sequence[ErrorDeclaration],
) -> Session:
    if not isinstance(path, str) or not path.startswith("/"):
        raise FeatureConfigurationError(
            'Use @router.webrtc("/path") with a path starting with /.'
        )
    if not isinstance(renegotiation, bool):
        raise FeatureConfigurationError("WebRTC renegotiation must be a boolean")
    if not inspect.isasyncgenfunction(factory):
        raise FeatureConfigurationError(
            "A WebRTC session must yield one Peer from an async generator"
        )
    local = factory.__name__ if name is None else name
    operation = session_name(router.declared_namespace, local)
    path = router.prefix + path
    gates = admission_requirements(
        requires, path=path, inherited=router.raises, raises=raises
    )
    try:
        return Session(
            path,
            operation,
            factory,
            (gates.dependencies[0], *router.dependencies, *gates.dependencies[1:]),
            gates.raises,
            _OFFERER_ADAPTER.validate_python(offerer),
            renegotiation,
            audio,
            video,
        )
    except ValidationError as error:
        raise FeatureConfigurationError(
            f"Invalid WebRTC session settings for {operation}: {error}"
        ) from error


def _mount(
    router: APIRouter,
    part: Session,
    options: WebRTC,
    *,
    feature: str,
) -> None:
    async def static_servers() -> _Servers:
        servers = options.ice_servers
        assert not callable(servers)
        return servers

    source = options.ice_servers if callable(options.ice_servers) else static_servers
    errors = session_errors(router.prefix + part.path, part.raises)

    async def finish(
        socket: WebSocket, servers: Annotated[_Servers, Depends(source)]
    ) -> Hello:
        await finish_admission(socket)
        credential_deadline(socket)
        return Hello(
            offerer=part.offerer,
            renegotiation=part.renegotiation,
            audio=part.audio,
            video=part.video,
            ice_servers=servers,
        )

    async def endpoint(
        socket: WebSocket,
        *,
        _protocol: Annotated[None, Depends(select_protocol)],
        _provider_inputs: Annotated[None, Depends(input_validator(source))],
        _factory_inputs: Annotated[None, Depends(input_validator(part.factory))],
        hello: Annotated[Hello, Depends(finish)],
        peer: Annotated[Peer, Depends(part.factory)],
    ) -> None:
        expires_at = await accept_peer(socket, peer, hello)
        await serve(
            socket,
            peer,
            hello,
            errors=errors,
            connect_by=negotiation_deadline(socket),
            timeout_seconds=options.connection_timeout_seconds,
            expires_at=expires_at,
        )

    endpoint.__dict__["__canon_admission__"] = opening(
        options.connection_timeout_seconds, errors
    )
    attach_route(
        endpoint,
        MountedSession(
            feature=feature,
            name=part.name,
            factory=part.factory,
            ice_provider=options.ice_servers if callable(options.ice_servers) else None,
            raises=part.raises,
            offerer=part.offerer,
            renegotiation=part.renegotiation,
            audio=part.audio,
            video=part.video,
            connection_timeout_seconds=options.connection_timeout_seconds,
        ),
    )
    router.add_api_websocket_route(
        part.path,
        endpoint,
        name=part.name,
        dependencies=part.dependencies,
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
