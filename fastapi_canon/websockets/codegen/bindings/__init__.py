from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib import import_module
from importlib.metadata import entry_points
from itertools import chain
from pathlib import Path
from typing import Protocol, runtime_checkable

from fastapi_canon.codegen import ClientLanguage
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets.codegen.ir import (
    SocketDecl,
    SocketProtocolDecl,
    UnsupportedSchemaError,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "BindingContext",
    "ProtocolBinding",
    "SocketBinding",
    "SocketProtocolName",
    "bind_sockets",
    "load_binding",
]

ENTRY_POINT_GROUP = "fastapi_canon.websockets.socket_bindings"
type SocketProtocolName = str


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

    def bind(self, context: BindingContext) -> SocketBinding:
        """Generate the typed client module for the sockets in *context*."""


def load_binding(reference: str) -> ProtocolBinding:
    if ":" in reference:
        module_name, _, attribute = reference.partition(":")
        try:
            binding = getattr(import_module(module_name), attribute)
        except (ImportError, AttributeError) as error:
            raise ConfigurationError(
                f"Cannot load socket binding {reference!r}: {error}"
            ) from error
    else:
        matches = entry_points(group=ENTRY_POINT_GROUP, name=reference)
        if not matches:
            raise ConfigurationError(
                f"Unknown socket binding {reference!r}; register it in the "
                f"{ENTRY_POINT_GROUP!r} entry point group or pass module:attr"
            )
        binding = next(iter(matches)).load()
    if not isinstance(binding, ProtocolBinding):
        raise ConfigurationError(
            f"Socket binding {reference!r} is not a ProtocolBinding"
        )
    return binding


def bind_sockets(
    sockets: Iterable[SocketDecl],
    bindings: Sequence[ProtocolBinding],
    language: ClientLanguage,
    *,
    contract: str | Path | None = None,
) -> dict[SocketProtocolName, SocketBinding]:
    sockets = tuple(sockets)
    declared: dict[str, list[SocketProtocolDecl]] = {}
    for socket in sockets:
        if socket.protocol is not None:
            protocols = declared.setdefault(socket.protocol.name, [])
            if socket.protocol not in protocols:
                protocols.append(socket.protocol)
    bound: dict[SocketProtocolName, SocketBinding] = {}
    modules: set[str] = set()
    for binding in bindings:
        name = binding.protocol
        if name in bound:
            raise UnsupportedSchemaError(f"Duplicate socket binding for {name!r}")
        if name not in declared:
            raise UnsupportedSchemaError(
                f"Socket binding {name!r} matches no socket protocol in the contract"
            )
        matching = tuple(
            socket
            for socket in sockets
            if socket.protocol is not None and socket.protocol.name == name
        )
        typed = any(socket.client_message is not None for socket in matching)
        if typed and not (
            language == "typescript"
            and getattr(binding, "accepts_typed_messages", False) is True
        ):
            raise UnsupportedSchemaError(
                f"Socket binding {name!r} cannot wrap typed JSON sockets; "
                "use a TypeScript binding that accepts typed messages"
            )
        context = BindingContext(
            language, tuple(declared[name]), contract, sockets=matching
        )
        result = binding.bind(context)
        _validate(name, result)
        if result.options is not None and language != "typescript":
            raise UnsupportedSchemaError("Socket binding options require TypeScript")
        if result.module in modules:
            raise UnsupportedSchemaError(
                f"Socket bindings share the module name {result.module!r}"
            )
        modules.add(result.module)
        bound[name] = result
    return bound


def _validate(protocol: str, binding: object) -> None:
    if not isinstance(binding, SocketBinding):
        raise UnsupportedSchemaError(
            f"Socket binding {protocol!r} must return a SocketBinding"
        )
    names = (binding.module, binding.open, binding.session)
    if binding.options is not None and not binding.options.isidentifier():
        raise UnsupportedSchemaError(
            "Socket binding options must name an exported type"
        )
    if not all(name.isidentifier() for name in names):
        raise UnsupportedSchemaError(
            f"Socket binding {protocol!r} module, open, and session must be identifiers"
        )
    if binding.open == binding.session:
        raise UnsupportedSchemaError(
            f"Socket binding {protocol!r} open and session must differ"
        )
