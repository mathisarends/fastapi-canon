from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from calc_client.context import Context


class CalculatorClient:
    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self.operations = ctx.websocket.calculator.operations
        self.session = ctx.websocket.calculator.session

    def session_url(
        self,
    ) -> str:
        return self._ctx.socket_url(
            "calculator.session",
            {},
        )
