from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Unpack

from fastapi import APIRouter as FastAPIRouter
from fastapi.params import Depends

from fastapi_canon.errors import ConfigurationError

from .gates import Requirements
from .http import HttpRouterKwargs
from .websocket_router import WebSocketRouter

if TYPE_CHECKING:
    from fastapi_canon.error import AnyError, ErrorDeclaration
    from fastapi_canon.integrations.webrtc import Peer
    from fastapi_canon.integrations.webrtc.declarations import Session
    from fastapi_canon.integrations.webrtc.media import Media
    from fastapi_canon.integrations.webrtc.signaling import Offerer
    from fastapi_canon.websockets.websocket import WebSocket


class WebRTCRouter(WebSocketRouter):
    def __init__(
        self, *, websocket: WebSocket | None = None, **kwargs: Unpack[HttpRouterKwargs]
    ) -> None:
        super().__init__(websocket=websocket, **kwargs)
        self._sessions: list[Session] = []

    def default_session_gate(self, protect: Callable[[Session], Session]) -> bool:
        declared = self._sessions
        self._sessions = [protect(session) for session in declared]
        return any(
            new is not old for new, old in zip(self._sessions, declared, strict=True)
        )

    def webrtc[Handler: Callable[..., AsyncIterator[Peer]]](
        self,
        path: str,
        *,
        name: str | None = None,
        audio: Media | None = None,
        video: Media | None = None,
        offerer: Offerer = "peer",
        renegotiation: bool = False,
        requires: Requirements = (),
        raises: Sequence[ErrorDeclaration] = (),
    ) -> Callable[[Handler], Handler]:
        if not isinstance(path, str):
            raise ConfigurationError('Use @router.webrtc("/path") with a string path.')
        from fastapi_canon.integrations.webrtc.declarations import declare_session  # noqa: PLC0415 -- load the transport only when used
        from fastapi_canon.integrations.webrtc.media import direction  # noqa: PLC0415 -- load the transport only when used

        def decorate(handler: Handler) -> Handler:
            session = declare_session(
                self,
                path,
                handler,
                name=name,
                audio=direction(audio),
                video=direction(video),
                offerer=offerer,
                renegotiation=renegotiation,
                requires=requires,
                raises=raises,
            )
            self._sessions.append(session)
            return handler

        return decorate


def webrtc_sessions(
    routers: Sequence[FastAPIRouter],
    *,
    prefix: str = "",
    dependencies: tuple[Depends, ...] = (),
    raises: tuple[AnyError, ...] = (),
) -> Iterator[Session]:
    for router in routers:
        inherited = raises
        if isinstance(router, WebRTCRouter):
            for session in router._sessions:
                yield session.inherit(
                    prefix,
                    dependencies,
                    raises,
                    namespace=router.inherited_namespace,
                )
            inherited = (*raises, *router.raises)
        for route in router.routes:
            child = getattr(route, "original_router", None)
            if isinstance(child, FastAPIRouter):
                context = getattr(route, "include_context", None)
                if context is None:
                    continue
                yield from webrtc_sessions(
                    (child,),
                    prefix=prefix + context.prefix,
                    dependencies=(*dependencies, *context.dependencies),
                    raises=inherited,
                )
