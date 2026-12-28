from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple


@dataclass(frozen=True, slots=True)
class SymbolValue:
    name: str = ""
    instance: bool = False
    receiver: str | None = None
    element: str = ""
    arguments: tuple[str, ...] = ()
    returns: SymbolValue | None = None
    awaits: SymbolValue | None = None


class Dependency(NamedTuple):
    value: SymbolValue
    line: int


class ProviderBinding(NamedTuple):
    implementation: str | None
    module: str
    aliased: bool = False


class ProviderAlias(NamedTuple):
    source: str
    module: str
    library: ast.expr | None


class GenericAlias(NamedTuple):
    module: str
    value: ast.expr
    parameters: Mapping[str, str] | None


class CallableSignature(NamedTuple):
    module: str
    accepted: ast.expr
    returned: ast.expr
    bindings: Mapping[str, str] | None
    seen: frozenset[int]
