from pathlib import Path

import pytest

from fastapi_canon.checks import analyze_error_contracts

PRELUDE = """
import logging
from bisect import bisect_left, insort
from collections.abc import Callable

import httpx
from sqlalchemy import select

from fastapi_canon import Error, Feature, Router


class Missing(Exception):
    pass


missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
feature = Feature(name="api", routers=[router], raises=[missing])


class Home:
    def __init__(self, *rooms: object) -> None:
        raise Missing


class Cabin:
    pass
"""


def diagnostics(tmp_path: Path, body: str, source: str = "") -> list[str]:
    endpoint = f'\n\n@router.get("/")\nasync def endpoint() -> None:\n    {body}\n'
    path = tmp_path / "api.py"
    path.write_text(PRELUDE + source + endpoint, encoding="utf-8")
    [operation] = analyze_error_contracts([tmp_path]).operations
    return [item.code for item in operation.diagnostics]


@pytest.mark.parametrize(
    ("alias", "body", "expected"),
    [
        ("type Next = Callable[[], Next]", "return step", []),
        ("type Next = Callable[[], Next]", "raise Missing", ["CAN001"]),
        ('Next = Callable[[], "Next"]', "return step", []),
        (
            "type Next = Callable[[], Other]\ntype Other = Callable[[], Next]",
            "return step",
            [],
        ),
    ],
    ids=["completes", "raises", "string", "mutual"],
)
def test_recursive_callable_aliases_terminate(
    tmp_path: Path, alias: str, body: str, expected: list[str]
) -> None:
    source = f"""
{alias}

def step() -> Next:
    {body}

def drive(value: Next) -> None:
    value()
"""

    assert diagnostics(tmp_path, "drive(step)", source) == expected


def test_unresolved_result_of_a_recursive_alias_is_incomplete(tmp_path: Path) -> None:
    source = """
type Next = Callable[[], Next]

def step() -> Next:
    return step

def drive(value: Next) -> None:
    value()()
"""

    assert diagnostics(tmp_path, "drive(step)", source) == ["CAN003"]


def test_recursive_alias_arguments_terminate(tmp_path: Path) -> None:
    source = """
type Loop[T] = Loop[Loop[T]]

def drive(value: Loop[int]) -> None:
    pass
"""

    assert diagnostics(tmp_path, "drive(1)", source) == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("bisect_left([1], 1, key=Home)", ["CAN001"]),
        ("insort([1], 1, key=Home)", ["CAN001"]),
        ("httpx.unlisted(Home)", ["CAN003"]),
        ("httpx.unlisted(anything=Home)", ["CAN003"]),
        ("httpx.Client().unlisted(1, Home)", ["CAN003"]),
        ("httpx.unlisted(lambda: Home())", ["CAN001"]),
        ("httpx.unlisted(Cabin)", []),
        ("bisect_left([Home], Home)", []),
        ("[].append(Home)", []),
        ("logging.getLogger().info('%s', Home)", []),
        ("select(Home)", []),
    ],
)
def test_class_arguments_are_uncertain_unless_the_callable_is_known(
    tmp_path: Path, body: str, expected: list[str]
) -> None:
    assert diagnostics(tmp_path, body) == expected
