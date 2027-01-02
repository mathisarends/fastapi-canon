from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple, Self


@dataclass(frozen=True, slots=True)
class SymbolValue:
    name: str = ""
    instance: bool = False
    receiver: str | None = None
    element: str = ""
    arguments: tuple[str, ...] = ()
    returns: SymbolValue | None = None
    awaits: SymbolValue | None = None
    item: SymbolValue | None = None
    subclassed: bool = False
    exact: bool = False

    def widened(self) -> SymbolValue:
        return replace(self, exact=False) if self.exact else self

    def declared_as(self, declared: SymbolValue) -> SymbolValue:
        known = self.exact and self.instance and declared.instance
        if known and self.name == declared.name:
            return replace(declared, exact=True)
        return declared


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


class ClassHierarchy(NamedTuple):
    classes: tuple[str, ...]
    subclasses: Mapping[str, Sequence[str]]
    unresolved: tuple[str, ...]

    @classmethod
    def of(cls, orders: Mapping[str, Sequence[str] | None]) -> Self:
        subclasses: dict[str, list[str]] = {}
        unresolved = []
        for name, order in orders.items():
            if order is None:
                unresolved.append(name)
                continue
            for base in order[1:]:
                subclasses.setdefault(base, []).append(name)
        return cls(tuple(orders), subclasses, tuple(unresolved))
