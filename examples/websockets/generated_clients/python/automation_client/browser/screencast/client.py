from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from automation_client.context import Context


class ScreencastClient:
    def __init__(self, ctx: Context) -> None:
        self.control = ctx.websocket.browser.screencast.control
        self.frames = ctx.websocket.browser.screencast.frames
        self.start = ctx.websocket.browser.screencast.start
        self.upload = ctx.websocket.browser.screencast.upload
