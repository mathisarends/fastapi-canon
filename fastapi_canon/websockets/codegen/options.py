from dataclasses import dataclass
from pathlib import Path

from .bindings import ProtocolBinding


@dataclass(frozen=True, slots=True)
class PythonClientOptions:
    package: str
    client_name: str | None = None
    source: str = "the OpenRPC document"
    bindings: tuple[ProtocolBinding, ...] = ()
    contract: str | Path | None = None


@dataclass(frozen=True, slots=True)
class TypeScriptClientOptions:
    client_name: str | None = None
    source: str = "the OpenRPC document"
    bindings: tuple[ProtocolBinding, ...] = ()
    contract: str | Path | None = None
