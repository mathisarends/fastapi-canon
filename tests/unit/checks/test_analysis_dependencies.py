from pathlib import Path

import pytest

from fastapi_canon.checks import analyze_error_contracts

PRELUDE = """
from dataclasses import dataclass, field
from typing import Annotated, ClassVar, NamedTuple

import attrs
from fastapi import Depends
from pydantic import BaseModel
from pydantic.dataclasses import dataclass as pydantic_dataclass

from fastapi_canon import Error, Feature, Router


class Missing(Exception):
    pass


missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
feature = Feature(name="api", routers=[router], raises=[missing])


def reject() -> None:
    raise Missing


Rejected = Annotated[None, Depends(reject)]
"""

ENDPOINT = """

@router.get("/")
def endpoint(params: Params = Depends()) -> None:
    pass
"""


def diagnostics(tmp_path: Path, source: str) -> list[str]:
    path = tmp_path / "api.py"
    path.write_text(PRELUDE + source + ENDPOINT, encoding="utf-8")
    [operation] = analyze_error_contracts([tmp_path]).operations
    return [item.code for item in operation.diagnostics]


@pytest.mark.parametrize(
    "source",
    [
        """
class Params:
    value: Rejected
""",
        """
@dataclass
class Params:
    value: ClassVar[Rejected] = None
""",
        """
@dataclass
class Params:
    value: Rejected = field(init=False, default=None)
""",
        """
@dataclass(init=False)
class Params:
    value: Rejected
""",
        """
class Base:
    value: Rejected

@dataclass
class Params(Base):
    other: int = 1
""",
        """
@dataclass
class Base:
    value: Rejected

@dataclass
class Params(Base):
    value: int
""",
        """
@dataclass
class Base:
    value: Rejected

class Params(Base):
    def __init__(self) -> None:
        pass
""",
    ],
    ids=[
        "plain",
        "class-variable",
        "field-outside-constructor",
        "constructor-disabled",
        "plain-base",
        "overridden-field",
        "written-constructor",
    ],
)
def test_fields_outside_the_constructor_are_not_dependencies(
    tmp_path: Path, source: str
) -> None:
    assert diagnostics(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        """
@dataclass
class Params:
    value: Rejected
""",
        """
@dataclass
class Params:
    value: None = Depends(reject)
""",
        """
@dataclass
class Base:
    value: Rejected

class Params(Base):
    other: int
""",
        """
class Params(BaseModel):
    value: Rejected
""",
        """
@pydantic_dataclass
class Params:
    value: Rejected
""",
        """
class Params(NamedTuple):
    value: Rejected
""",
        """
@attrs.define
class Params:
    value: Rejected
""",
    ],
    ids=[
        "dataclass",
        "dataclass-default",
        "inherited-dataclass",
        "model",
        "pydantic-dataclass",
        "named-tuple",
        "attrs",
    ],
)
def test_fields_of_generated_constructors_are_dependencies(
    tmp_path: Path, source: str
) -> None:
    assert diagnostics(tmp_path, source) == ["CAN001"]
