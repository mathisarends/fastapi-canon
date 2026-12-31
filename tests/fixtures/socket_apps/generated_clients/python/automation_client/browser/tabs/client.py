from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from automation_client.context import Context


class TabsClient:
    def __init__(self, ctx: Context) -> None:
        self.open = ctx.websocket.browser.tabs.open
