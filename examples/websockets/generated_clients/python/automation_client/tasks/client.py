from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from automation_client.context import Context


class TasksClient:
    def __init__(self, ctx: Context) -> None:
        self.create = ctx.websocket.tasks.create
        self.delete = ctx.websocket.tasks.delete
        self.list = ctx.websocket.tasks.list
        self.updated = ctx.websocket.tasks.updated
