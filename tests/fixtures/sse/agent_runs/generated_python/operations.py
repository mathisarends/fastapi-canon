from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import Context


class Operations:
    def __init__(self, ctx: Context) -> None:
        self.stream_prompt = ctx.sse.stream_prompt
        self.stream_run_events = ctx.sse.stream_run_events
