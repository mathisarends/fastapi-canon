from contextlib import AbstractAsyncContextManager

from ..bindings import calc as _socket_binding_calc
from ..internal import WebSocketClientCore
from ..routes import CALCULATOR_OPERATIONS
from ..sockets import SOCKETS, SocketName, open_socket, resolve_socket_endpoint


class Calculator:
    def __init__(self, core: WebSocketClientCore) -> None:
        self._core = core

    async def operations(self) -> list[str]:
        """List the operations the calc protocol supports."""
        return await self._core.request(
            CALCULATOR_OPERATIONS,
        )

    def session(self) -> AbstractAsyncContextManager[_socket_binding_calc.CalcSession]:
        """Evaluate calc commands."""
        return _socket_binding_calc.open_calc(
            open_socket(
                resolve_socket_endpoint(
                    SOCKETS[SocketName.CALCULATOR_SESSION],
                    self._core.variables,
                ),
                self._core.socket_opener,
            )
        )
