from collections.abc import Awaitable, Callable, Mapping, Sequence
from types import NoneType
from typing import Any, Unpack, cast, overload

from fastapi import APIRouter, FastAPI

from fastapi_canon.error.contributions import RegistryContributions
from fastapi_canon.websockets.connection import RpcWebSocket
from fastapi_canon.websockets.contract import (
    RpcContract,
    ServerVariable,
    ServerVariableName,
)
from fastapi_canon.websockets.endpoints import (
    RpcAnyEndpoint,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
)
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.namespace import WebSocketNamespace
from fastapi_canon.websockets.options import (
    EndpointOptions,
    RpcSocketOptions,
    ServeOptions,
    StreamOptions,
)
from fastapi_canon.websockets.protocol import RpcProtocol

from .handlers import RouterHandlers
from .mounting import MountEndpoint

type _CustomHandler = Callable[..., Awaitable[None]]


class DefinitionRoutes:
    prefix: str

    def bind_definition(
        self,
        router: APIRouter,
        handlers: RouterHandlers,
        *,
        path: str | None,
        namespaces: Sequence[WebSocketNamespace] | None,
    ) -> None:
        self._definition = handlers.service
        self._handlers = handlers
        self._mount_endpoint = MountEndpoint(router, handlers)
        self.drain = self._definition.drain
        self._mount_default(path, namespaces)

    def _mount_default(
        self, path: str | None, namespaces: Sequence[WebSocketNamespace] | None
    ) -> None:
        match path, namespaces:
            case None, None:
                return
            case str(), Sequence():
                self.socket(path, namespaces=namespaces)
                self._definition.freeze()
            case _:
                raise ProtocolDefinitionError(
                    "CanonWebSocketRouter needs path and namespaces together"
                )

    @property
    def error_registries(self) -> RegistryContributions:
        return self._mount_endpoint.registries

    @property
    def protocol(self) -> RpcProtocol:
        return self._definition.protocol

    @property
    def endpoints(self) -> tuple[RpcAnyEndpoint, ...]:
        return self._definition.endpoints

    @property
    def version(self) -> int:
        return self._definition.version

    def endpoint(self, name: str) -> RpcAnyEndpoint:
        return self._definition.endpoint(name)

    def freeze(self) -> RpcProtocol:
        return self._definition.freeze()

    def match(self, path: str) -> tuple[RpcAnyEndpoint, dict[str, str]] | None:
        return self._definition.match(path)

    async def serve(
        self,
        socket: RpcWebSocket,
        options: ServeOptions | None = None,
        *,
        root_path: str = "",
    ) -> None:
        await self._definition.serve(
            socket, self._handlers.with_defaults(options), root_path=root_path
        )

    def contract(
        self,
        *,
        title: str,
        base_url: str,
        description: str = "Typed JSON-RPC API.",
        variables: Mapping[ServerVariableName, ServerVariable] | None = None,
        app: FastAPI | None = None,
    ) -> RpcContract:
        return self._definition.contract(
            title=title,
            base_url=base_url,
            description=description,
            variables=variables,
            app=app,
        )

    @overload
    def socket(
        self,
        path: str,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace],
        context: type[None] = NoneType,
        serve: _CustomHandler | None = None,
        **options: Unpack[RpcSocketOptions],
    ) -> RpcEndpoint[None]: ...

    @overload
    def socket[ContextT](
        self,
        path: str,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace],
        context: type[ContextT],
        serve: _CustomHandler | None = None,
        **options: Unpack[RpcSocketOptions],
    ) -> RpcEndpoint[ContextT]: ...

    @overload
    def socket(
        self,
        path: str,
        handler: Callable[..., Any],
        /,
        *,
        context: type[None] = NoneType,
        serve: _CustomHandler | None = None,
        **options: Unpack[EndpointOptions],
    ) -> RpcSocketEndpoint[None]: ...

    @overload
    def socket[ContextT](
        self,
        path: str,
        handler: Callable[..., Any],
        /,
        *,
        context: type[ContextT],
        serve: _CustomHandler | None = None,
        **options: Unpack[EndpointOptions],
    ) -> RpcSocketEndpoint[ContextT]: ...

    def socket(
        self,
        path: str,
        handler: Callable[..., Any] | None = None,
        /,
        *,
        namespaces: Sequence[WebSocketNamespace] | None = None,
        context: type[Any] = NoneType,
        serve: _CustomHandler | None = None,
        **options: Unpack[RpcSocketOptions],
    ) -> RpcEndpoint[Any] | RpcSocketEndpoint[Any]:
        options.setdefault("before_accept", self._handlers.before_accept)
        selected = self._handlers.endpoint_context(context)
        full_path = self.prefix + path
        endpoint: RpcEndpoint[Any] | RpcSocketEndpoint[Any]
        match handler, namespaces:
            case None, _:
                endpoint = self._definition.socket(
                    full_path,
                    namespaces=() if namespaces is None else namespaces,
                    context=selected,
                    **options,
                )
            case _, None:
                endpoint = self._definition.socket(
                    full_path,
                    handler,
                    context=selected,
                    **cast(EndpointOptions, options),
                )
            case _:
                raise ProtocolDefinitionError(
                    "RPC sockets accept either namespaces or a handler"
                )
        self._mount_endpoint(endpoint, serve)
        return endpoint

    @overload
    def stream(
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        *,
        context: type[None] = NoneType,
        serve: _CustomHandler | None = None,
        **options: Unpack[StreamOptions],
    ) -> RpcStreamEndpoint[None]: ...

    @overload
    def stream[ContextT](
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        *,
        context: type[ContextT],
        serve: _CustomHandler | None = None,
        **options: Unpack[StreamOptions],
    ) -> RpcStreamEndpoint[ContextT]: ...

    def stream(
        self,
        path: str,
        stream: Callable[..., Any],
        /,
        *,
        context: type[Any] = NoneType,
        serve: _CustomHandler | None = None,
        **options: Unpack[StreamOptions],
    ) -> RpcStreamEndpoint[Any]:
        options.setdefault("before_accept", self._handlers.before_accept)
        endpoint = self._definition.stream(
            self.prefix + path,
            stream,
            context=self._handlers.endpoint_context(context),
            **options,
        )
        self._mount_endpoint(endpoint, serve)
        return endpoint

    def mount[ContextT](
        self,
        endpoint: (
            RpcEndpoint[ContextT]
            | RpcStreamEndpoint[ContextT]
            | RpcSocketEndpoint[ContextT]
        ),
        *,
        handler: _CustomHandler | None = None,
    ) -> None:
        self._mount_endpoint(endpoint, handler)
