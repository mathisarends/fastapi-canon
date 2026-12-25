from importlib import import_module
from typing import TYPE_CHECKING

from .services import Services, running

if TYPE_CHECKING:
    from fastapi_canon.websockets.testing.client import WebSocketTestClient
    from fastapi_canon.websockets.testing.sockets import SocketFaults
    from fastapi_canon.websockets.testing.transport import InMemorySocketFactory
else:
    _MODULES = {
        "InMemorySocketFactory": "transport",
        "SocketFaults": "sockets",
        "WebSocketTestClient": "client",
    }

    def __getattr__(name: str) -> object:
        module = _MODULES.get(name)
        if module is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        value = getattr(
            import_module(f"fastapi_canon.websockets.testing.{module}"), name
        )
        globals()[name] = value
        return value


__all__ = [
    "InMemorySocketFactory",
    "Services",
    "SocketFaults",
    "WebSocketTestClient",
    "running",
]


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
