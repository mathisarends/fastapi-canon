import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent, indent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

SOURCE = """
import asyncio
import dataclasses
from collections.abc import Callable, Mapping
from functools import partial
from typing import Protocol

import httpx
from pydantic import BaseModel, TypeAdapter

from unscanned_package import Unscanned

from fastapi_canon import Error, Router


class Missing(Exception):
    pass


missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()


def fail() -> None:
    raise Missing


class Config(BaseModel):
    name: str

    def save(self) -> None:
        fail()

    @classmethod
    def load(cls) -> "Config":
        return cls.model_validate({"name": "a"})


class Driver:
    def __init__(self) -> None:
        fail()


class Detached(Unscanned):
    pass


class Engine:
    pass


class FailingEngine(Engine):
    def __init__(self) -> None:
        fail()

    def clone(self) -> Engine:
        return type(self)()


class Service:
    def __init__(self) -> None:
        self._drivers: dict[str, type[Driver]] = {"default": Driver}
        self._handlers: dict[str, Callable[[], None]] = {"default": fail}

    @property
    def handler(self) -> Callable[[], None]:
        return fail

    @property
    def client(self) -> httpx.Client:
        return httpx.Client()

    def build(self, name: str) -> None:
        self._drivers[name]()

    def handle(self, name: str) -> None:
        self._handlers[name]()


class Port(Protocol):
    def run(self) -> None: ...


class DomainError(Exception):
    pass


class Gone(DomainError):
    pass


type Registry = Mapping[str, type[Driver]]

DRIVERS: dict[str, type[Driver]] = {"default": Driver}
ALIASED: Registry = {"default": Driver}
STACK: list[type[Driver]] = [Driver]
ENGINES: dict[str, type[Engine]] = {"default": FailingEngine}
PORTS: dict[str, type[Port]] = {}
ERRORS: dict[str, type[Missing]] = {"default": Missing}
DOMAIN_ERRORS: dict[str, type[DomainError]] = {"default": Gone}
HANDLERS = {"default": fail}
EXTENDED = {"default": print}


def register() -> None:
    EXTENDED["other"] = fail

PARSERS = {"int": int, "float": float}


def call(work: Callable[[], None]) -> None:
    work()


async def offload(work: Callable[[], None]) -> None:
    await asyncio.to_thread(work)


@router.post("/{name}", status_code=204, raises=[missing])
async def endpoint(name: str, other, *args) -> None:
"""


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[[str], dict[str, Any]]:
    def run(body: str) -> dict[str, Any]:
        source = SOURCE + indent(dedent(body), "    ") + "\n"
        (tmp_path / "api.py").write_text(source, encoding="utf-8")
        canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
        report = json.loads(capsys.readouterr().out)["applications"][0]["report"]
        [operation] = report["operations"]
        result: dict[str, Any] = operation
        return result

    return run


@pytest.mark.parametrize(
    "body",
    [
        "config = Config.model_validate({})\nawait asyncio.to_thread(config.save)",
        "Config.model_validate_json('{}').save()",
        "Config.load().model_copy().save()",
        "DRIVERS[name]()",
        "driver = DRIVERS[name]\ndriver()",
        "DRIVERS.get(name)()",
        "ALIASED[name]()",
        "STACK[0]()",
        "await asyncio.to_thread(DRIVERS[name])",
        "ENGINES[name]()",
        "Service().build(name)",
        "FailingEngine.clone(other)",
        "await offload(fail)",
        "await asyncio.to_thread(fail if name else print)",
        "PARSERS[fail()]('1')",
        "TypeAdapter(list[Driver])",
        "raise ERRORS[name]()",
        "TypeAdapter(Driver | None)",
        "work = partial(fail)\nawait asyncio.to_thread(work)",
    ],
)
def test_inferred_calls_raise_their_declared_error(
    analyze: Callable[[str], dict[str, Any]], body: str
) -> None:
    operation = analyze(body)

    assert operation["diagnostics"] == []
    assert operation["complete"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "await asyncio.to_thread(other.save)",
            "unresolved callback other.save: candidate api.Config.save; "
            "annotate the receiver",
        ),
        ("await asyncio.to_thread(other)", "unresolved callback: other"),
        ("await asyncio.to_thread(*args)", "unresolved callback: *args"),
        (
            "await asyncio.to_thread(HANDLERS[name])",
            "unresolved callback: HANDLERS[name]",
        ),
        (
            "await asyncio.to_thread(Service().handler)",
            "unresolved callback: Service().handler",
        ),
        ("HANDLERS[name]()", "unresolved call: HANDLERS[name]"),
        ("HANDLERS.get(name)()", "unresolved call: HANDLERS.get(name)"),
        ("handlers = {'a': fail}\nhandlers[name]()", "unresolved call: handlers[name]"),
        (
            "handlers = {'a': print}\nhandlers['b'] = fail\nhandlers[name]()",
            "unresolved call: handlers[name]",
        ),
        (
            "handlers = {**HANDLERS}\nhandlers[name]()",
            "unresolved call: handlers[name]",
        ),
        ("EXTENDED[name]()", "unresolved call: EXTENDED[name]"),
        (
            "next(iter(DRIVERS.values()))()",
            "unresolved call: next(iter(DRIVERS.values()))",
        ),
        ("call(HANDLERS[name])", "unresolved call: work"),
        ("call(next(iter(HANDLERS.values())))", "unresolved call: work"),
        ("PORTS[name]()", "abstract class without scanned implementation: api.Port"),
        (
            "raise DOMAIN_ERRORS[name]()",
            "unresolved raised exception: DOMAIN_ERRORS[name](). "
            "Give the helper a precise return type",
        ),
        ("Service().handle(name)", "unresolved call: self._handlers[name]"),
        ("Service().handler()", "unresolved call: Service().handler"),
        ("Service().save()", "unresolved call: Service().save"),
        ("other: Detached\nother.run()", "unresolved call: other.run"),
        (
            "other: Detached\nawait asyncio.to_thread(other.run)",
            "unresolved callback: other.run",
        ),
    ],
)
def test_unresolved_calls_are_incomplete(
    analyze: Callable[[str], dict[str, Any]], body: str, message: str
) -> None:
    operation = analyze(body)

    assert [(item["code"], item["message"]) for item in operation["diagnostics"]] == [
        ("CAN003", message)
    ]


@pytest.mark.parametrize(
    "body",
    [
        "PARSERS[name]('1')",
        "PARSERS.get(name, str)('1')",
        "parsers = {'int': int}\nparsers[name]('1')",
        "await asyncio.to_thread(PARSERS[name], '1')",
        "await asyncio.to_thread(other.unlisted)",
        "await asyncio.to_thread(Service().client.get, '/')",
        "await asyncio.to_thread(Config(name='a').model_dump)",
        "sorted(args, key=None)",
        "print(other.save)",
        "httpx.post(name, json=other.save)",
        "dataclasses.replace(other, target=other)",
        "TypeAdapter(dict[str, int])",
        "type(name)()",
    ],
)
def test_library_callables_stay_complete(
    analyze: Callable[[str], dict[str, Any]], body: str
) -> None:
    operation = analyze(f"{body}\nfail()")

    assert operation["diagnostics"] == []
    assert operation["complete"]
