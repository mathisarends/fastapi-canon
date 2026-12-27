from __future__ import annotations

from typing import TYPE_CHECKING

from .screencast import ScreencastClient
from .tabs import TabsClient

if TYPE_CHECKING:
    from automation_client.context import Context


class BrowserClient:
    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self.cdp = ctx.websocket.browser.cdp
        self.screencast = ScreencastClient(ctx)
        self.tabs = TabsClient(ctx)

    def cdp_url(
        self,
    ) -> str:
        return self._ctx.socket_url(
            "browser.cdp",
            {},
        )
