from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from inspect import BoundArguments
from typing import Any

from fastapi.params import Depends as Dependency
from starlette.requests import HTTPConnection

from fastapi_canon.dependency_graph import DependencyCache, DependencyNode
from fastapi_canon.error import AnyError

from .credentials import CredentialInput

type Check = Callable[..., object]
type Resolve = Callable[[type], Awaitable[object]]


@dataclass(frozen=True, slots=True, kw_only=True)
class ValueDependency(Dependency):
    value_type: type
    source: Check


@dataclass(frozen=True, slots=True, kw_only=True)
class AuthenticationDependency(ValueDependency):
    credential: CredentialInput | None = None
    expires_at: Callable[[Any], float] | None


@dataclass(frozen=True, slots=True, eq=False)
class GateStep:
    dependency: Dependency
    check: Check
    denied: AnyError | None = None
    raises: tuple[AnyError, ...] = ()

    @property
    def value_type(self) -> type | None:
        if isinstance(self.dependency, ValueDependency):
            return self.dependency.value_type
        return None


@dataclass(frozen=True, slots=True, eq=False)
class GateResult:
    name: str
    step: GateStep
    value: object

    def __call__(self) -> object:
        return self.value


@dataclass(frozen=True, slots=True, eq=False)
class BranchInputs:
    graph: DependencyNode
    resolve: Callable[
        [HTTPConnection, Resolve, DependencyCache], Awaitable[BoundArguments]
    ]


@dataclass(frozen=True, slots=True)
class Candidate:
    step: GateStep
    arguments: tuple[str, ...]
    injected: tuple[tuple[str, type], ...]
    connection: str | None
    dependencies: BranchInputs | None


type Branch = tuple[Candidate, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class AlternativeDependency(Dependency):
    source: Check
    branches: tuple[Branch, ...]
    guaranteed: frozenset[type]
    services: tuple[type, ...]


async def open_access() -> None:
    return None


PUBLIC = GateStep(Dependency(open_access), open_access)


def is_public(dependencies: Iterable[object]) -> bool:
    return any(item is PUBLIC.dependency for item in dependencies)


def outputs(dependency: object) -> frozenset[type]:
    match dependency:
        case ValueDependency():
            return frozenset((dependency.value_type,))
        case AlternativeDependency():
            return dependency.guaranteed
        case _:
            return frozenset()


def constituent_dependencies(dependencies: Iterable[object]) -> frozenset[object]:
    pending = list(dependencies)
    found: set[object] = set()
    while pending:
        item = pending.pop()
        if item in found:
            continue
        found.add(item)
        if isinstance(item, AlternativeDependency):
            for branch in item.branches:
                pending.extend(candidate.step.dependency for candidate in branch)
    return frozenset(found)
