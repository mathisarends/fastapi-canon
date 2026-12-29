from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.fixtures.sse.generated_python.context import Context


class RunsClient:
    def __init__(self, ctx: Context) -> None:
        self.end = ctx.sse.runs.end
        self.events = ctx.sse.runs.events
