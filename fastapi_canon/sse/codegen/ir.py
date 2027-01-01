from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fastapi_canon.codegen.openapi import (
    Declaration,
    EnumAlias,
    StringEnum,
    Type,
)


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    argument: str
    location: Literal["path", "query", "header"]
    type: Type
    required: bool
    explode: bool = True


@dataclass(frozen=True, slots=True)
class Body:
    type: Type
    required: bool
    media_type: str = "application/json"


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    status: str
    type: Type
    media_type: str


@dataclass(frozen=True, slots=True)
class SecurityScheme:
    name: str
    kind: str
    location: str | None
    parameter: str | None


@dataclass(frozen=True, slots=True)
class Operation:
    operation_id: str
    name: str
    namespace: tuple[str, ...]
    directory: str
    path: str
    method: str
    parameters: tuple[Parameter, ...]
    body: Body | None
    event: Type
    response_status: str
    errors: tuple[ErrorResponse, ...]
    security: tuple[dict[str, list[str]], ...]
    summary: str = ""
    description: str = ""
    deprecated: bool = False
    canon_stream: bool = False
    problems: tuple[tuple[str, Type], ...] = ()
    http_problems: tuple[tuple[str, Type], ...] = ()
    envelope: bool = False
    resumable: bool = False


@dataclass(frozen=True, slots=True)
class Contract:
    operations: tuple[Operation, ...]
    declarations: tuple[Declaration, ...]
    security_schemes: tuple[SecurityScheme, ...]

    @property
    def enum_names(self) -> tuple[str, ...]:
        return tuple(
            item.name
            for item in self.declarations
            if isinstance(item.type, StringEnum | EnumAlias)
        )
