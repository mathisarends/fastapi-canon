from contextlib import AbstractAsyncContextManager

from ...contracts import BrowserScreencastStartParams, BrowserTabsOpenParams, Tab
from ..internal import UNSET, UnsetType, WebSocketClientCore
from ..routes import BROWSER_SCREENCAST_START, BROWSER_TABS_OPEN
from ..sockets import SOCKETS, Socket, SocketName, open_socket, resolve_socket_endpoint
from ..streams import (
    BINARY_STREAMS,
    BinaryChannel,
    BinaryReceiver,
    BinarySender,
    BinaryStreamName,
    open_binary_stream,
    resolve_stream_endpoint,
)


class BrowserTabs:
    def __init__(self, core: WebSocketClientCore) -> None:
        self._core = core

    async def open(
        self,
        *,
        url: str,
    ) -> Tab:
        """Open a browser tab."""
        values: dict[str, object] = {}
        values["url"] = url
        params = BrowserTabsOpenParams.model_validate(values)
        return await self._core.request(
            BROWSER_TABS_OPEN,
            params=params,
        )


class BrowserScreencast:
    def __init__(self, core: WebSocketClientCore) -> None:
        self._core = core

    async def start(
        self,
        *,
        quality: int | UnsetType = UNSET,
    ) -> None:
        """Start the browser screencast."""
        values: dict[str, object] = {}
        if quality is not UNSET:
            values["quality"] = quality
        params = BrowserScreencastStartParams.model_validate(values)
        await self._core.request(
            BROWSER_SCREENCAST_START,
            params=params,
        )

    def frames(self) -> AbstractAsyncContextManager[BinaryReceiver]:
        """Raw screencast frames as binary WebSocket messages."""
        return open_binary_stream(
            resolve_stream_endpoint(
                BINARY_STREAMS[BinaryStreamName.BROWSER_SCREENCAST_FRAMES],
                self._core.variables,
            ),
            self._core.stream_opener,
            BinaryReceiver,
        )

    def control(self) -> AbstractAsyncContextManager[BinaryChannel]:
        """Receive frames while sending input events back."""
        return open_binary_stream(
            resolve_stream_endpoint(
                BINARY_STREAMS[BinaryStreamName.BROWSER_SCREENCAST_CONTROL],
                self._core.variables,
            ),
            self._core.stream_opener,
            BinaryChannel,
        )

    def upload(self) -> AbstractAsyncContextManager[BinarySender]:
        """Upload a recorded screencast as binary WebSocket messages."""
        return open_binary_stream(
            resolve_stream_endpoint(
                BINARY_STREAMS[BinaryStreamName.BROWSER_SCREENCAST_UPLOAD],
                self._core.variables,
            ),
            self._core.stream_opener,
            BinarySender,
        )


class Browser:
    def __init__(self, core: WebSocketClientCore) -> None:
        self._core = core
        self.tabs = BrowserTabs(core)
        self.screencast = BrowserScreencast(core)

    def cdp(self) -> AbstractAsyncContextManager[Socket[str, str]]:
        """Proxy the Chrome DevTools Protocol unchanged."""
        return open_socket(
            resolve_socket_endpoint(
                SOCKETS[SocketName.BROWSER_CDP],
                self._core.variables,
            ),
            self._core.socket_opener,
        )
