from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from typing import Protocol, runtime_checkable

from fastapi_canon.codegen import ClientLanguage
from fastapi_canon.websockets.codegen.ir import SocketDecl, SocketProtocolDecl

__all__ = ["BindingContext", "ProtocolBinding", "SocketBinding"]


@dataclass(frozen=True, slots=True)
class BindingContext:
    language: ClientLanguage
    protocols: tuple[SocketProtocolDecl, ...]
    contract: str | Path | None = None
    sockets: tuple[SocketDecl, ...] = field(default=(), kw_only=True)

    def schemas(self) -> tuple[str, ...]:
        resolved = chain.from_iterable(
            protocol.resolve_schemas(self.contract) for protocol in self.protocols
        )
        return tuple(dict.fromkeys(resolved))


@dataclass(frozen=True, slots=True)
class SocketBinding:
    module: str
    source: str
    open: str
    session: str
    options: str | None = field(default=None, kw_only=True)


@runtime_checkable
class ProtocolBinding(Protocol):
    """Generates typed client access for sockets that declare one protocol."""

    @property
    def protocol(self) -> str:
        """Socket protocol URI this binding generates access for."""

    @property
    def accepts_typed_messages(self) -> bool:
        """Whether the TypeScript session accepts decoded JSON socket messages."""

    def bind(self, context: BindingContext) -> SocketBinding:
        """Generate the typed client module for the sockets in *context*."""
