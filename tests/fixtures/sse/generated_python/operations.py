from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import Context


class Operations:
    def __init__(self, ctx: Context) -> None:
        self.nested_events = ctx.sse.nested_events
