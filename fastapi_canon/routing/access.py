from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import Final, Literal


class Access(Enum):
    MISSING = auto()
    PUBLIC = auto()
    PROTECTED = auto()
    CONFLICT = auto()

    def then(self, local: Access) -> Access:
        if self is Access.CONFLICT or local is Access.MISSING:
            return self
        if self is Access.PROTECTED and local is Access.PUBLIC:
            return Access.CONFLICT
        return local


public: Final[Literal[Access.PUBLIC]] = Access.PUBLIC


@dataclass(frozen=True, slots=True)
class AccessDeclaration:
    name: str
    source: Callable[..., object]
    access: Access
