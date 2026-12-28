import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent, indent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

PRELUDE = """
import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Protocol

import httpx
from dishka import Provider, Scope, provide

from fastapi_canon import Router, Error, Feature, Inject, Scoped

class Missing(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
feature = Feature(name="api", routers=[router], raises=[missing])

def fail() -> None:
    raise Missing()

class Service:
    async def run(self) -> None:
        fail()

class Other:
    async def run(self) -> None:
        pass

Factory = Callable[[str], Service]

class Holder:
    def __init__(self, factory: Factory) -> None:
        self._factory = factory

    async def go(self) -> None:
        await self._factory("x").run()
"""


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[[str], dict[str, Any]]:
    def run(source: str) -> dict[str, Any]:
        (tmp_path / "api.py").write_text(
            dedent(PRELUDE) + dedent(source), encoding="utf-8"
        )
        canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
        report: dict[str, Any] = json.loads(capsys.readouterr().out)["applications"][0][
            "report"
        ]
        [operation] = report["operations"]
        result: dict[str, Any] = operation
        return result

    return run


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
            async def execute(operation: Callable[[], Awaitable[None]]) -> None:
                await operation()

            async def job(value: int) -> None:
                fail()

            @router.get("/")
            async def endpoint() -> None:
                await execute(partial(job, 1))
            """,
            id="argument-partial",
        ),
        pytest.param(
            """
            class Runner:
                async def execute(self, operation: Callable[[], Awaitable[None]]) -> None:
                    await operation()

            @router.get("/")
            async def endpoint(runner: Inject[Runner], service: Inject[Service]) -> None:
                await runner.execute(service.run)
            """,
            id="argument-bound-method",
        ),
        pytest.param(
            """
            class Cache:
                async def run(self, *, producer: Callable[[], Awaitable[None]]) -> None:
                    await asyncio.create_task(producer())

            @router.get("/")
            async def endpoint(cache: Inject[Cache], service: Inject[Service]) -> None:
                await cache.run(producer=lambda: service.run())
            """,
            id="argument-lambda",
        ),
        pytest.param(
            """
            class Port(ABC):
                @abstractmethod
                def clean(self) -> None: ...

            class Implementation(Port):
                def clean(self) -> None:
                    fail()

            @router.get("/")
            async def endpoint(port: Inject[Port]) -> None:
                await asyncio.to_thread(port.clean)
            """,
            id="argument-abstract-method",
        ),
        pytest.param(
            """
            class Browser:
                def __init__(self) -> None:
                    self._holder = Holder(self._open)

                def _open(self, url: str) -> Service:
                    return Service()

            @router.get("/")
            async def endpoint(browser: Inject[Browser]) -> None:
                await browser._holder.go()
            """,
            id="held-constructor-argument",
        ),
        pytest.param(
            """
            @dataclass
            class Cleanup:
                name: str
                action: Callable[[], Awaitable[None]]

            @router.get("/")
            async def endpoint(service: Inject[Service]) -> None:
                for cleanup in [Cleanup("a", service.run), Cleanup("b", action=service.run)]:
                    await cleanup.action()
            """,
            id="held-dataclass-field",
        ),
        pytest.param(
            """
            class AppProvider(Provider):
                @provide(scope=Scope.APP)
                def factory(self, service: Service) -> Factory:
                    def build(url: str) -> Service:
                        return service
                    return build

                @provide(scope=Scope.APP)
                def holder(self, factory: Factory) -> Holder:
                    return Holder(factory)

            @router.get("/")
            async def endpoint(holder: Inject[Holder]) -> None:
                await holder.go()
            """,
            id="dishka-provider-method",
        ),
        pytest.param(
            """
            class AppProvider(Provider):
                @provide(scope=Scope.APP)
                def factory(self) -> Factory:
                    return lambda url: Service()

                holder = provide(Holder, scope=Scope.APP)

            @router.get("/")
            async def endpoint(holder: Inject[Holder]) -> None:
                await holder.go()
            """,
            id="dishka-provided-class",
        ),
        pytest.param(
            """
            class Tracks(Protocol):
                def __call__(self, name: str) -> None: ...

            class AppProvider(Provider):
                @provide(scope=Scope.APP)
                def tracks(self) -> Tracks:
                    return lambda name: fail()

            @router.get("/")
            async def endpoint(tracks: Inject[Tracks]) -> None:
                tracks("x")
            """,
            id="dishka-callable-protocol",
        ),
        pytest.param(
            """
            @router.get("/")
            async def endpoint(scope: Inject[Scoped[Service]]) -> None:
                async with scope.open() as service:
                    await service.run()
            """,
            id="scoped-service",
        ),
        pytest.param(
            """
            class Save:
                async def __call__(self) -> None:
                    fail()

            @router.get("/")
            async def endpoint(saves: Inject[Scoped[Save]]) -> None:
                async with saves.open() as save:
                    await save()
            """,
            id="scoped-callable",
        ),
        pytest.param(
            """
            class UnitOfWork[T](ABC):
                @abstractmethod
                def __call__(self) -> AbstractAsyncContextManager[T]: ...

            class Sessions[T](UnitOfWork[T]):
                @asynccontextmanager
                async def __call__(self) -> AsyncGenerator[T]:
                    yield None

            @router.get("/")
            async def endpoint(sessions: Inject[UnitOfWork[Service]]) -> None:
                async with sessions() as service:
                    await service.run()
            """,
            id="generic-context-manager",
        ),
        pytest.param(
            """
            @router.get("/")
            async def endpoint(service: Service | None) -> None:
                current, service = service, None
                items = [current for _ in range(3)]
                for item in tuple(items):
                    await items[0].run()
            """,
            id="unpacked-and-contained",
        ),
        pytest.param(
            """
            @router.get("/")
            async def endpoint(value: object) -> None:
                if not isinstance(value, Service):
                    raise ValueError()
                await value.run()
            """,
            id="negative-isinstance-guard",
        ),
        pytest.param(
            """
            async def make() -> Service:
                return Service()

            @router.get("/")
            async def endpoint() -> None:
                try:
                    service = await make()
                except ValueError:
                    return
                await service.run()
            """,
            id="try-with-exiting-handlers",
        ),
        pytest.param(
            """
            class Row:
                @property
                def name(self) -> str:
                    fail()
                    return ""

            @router.get("/")
            async def endpoint(key: str) -> None:
                row: Row | None = httpx.get("x").json()
                getattr(row, key)
            """,
            id="annotated-library-result",
        ),
    ],
)
def test_values_reach_the_application_code_that_raises(
    analyze: Callable[[str], dict[str, Any]], source: str
) -> None:
    operation = analyze(source)

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][-1] == "api.fail"
    assert operation["complete"]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
            async def execute(search: Callable[..., object]) -> None:
                search("x")

            @router.get("/")
            async def endpoint() -> None:
                async with httpx.AsyncClient() as client:
                    await execute(client.get)
            """,
            id="library-callable-argument",
        ),
        pytest.param(
            """
            import time

            class Clock:
                def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
                    self._now = now

                def read(self) -> float:
                    return self._now()

            @router.get("/")
            async def endpoint() -> None:
                Clock().read()
            """,
            id="library-default",
        ),
        pytest.param(
            """
            class Controller:
                async def cancel(self, request_id: int) -> None:
                    fail()

            @router.get("/")
            async def endpoint() -> None:
                task: asyncio.Task[None] | None = None
                task = asyncio.ensure_future(asyncio.sleep(1))
                task.cancel()
            """,
            id="annotated-local",
        ),
    ],
)
def test_library_values_are_complete(
    analyze: Callable[[str], dict[str, Any]], source: str
) -> None:
    operation = analyze(source)

    assert operation["diagnostics"] == []
    assert operation["complete"]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        pytest.param(
            """
            async def execute(operation: Callable[[], Awaitable[None]]) -> None:
                await operation()

            @router.get("/")
            async def endpoint(operation: Callable[[], Awaitable[None]]) -> None:
                await execute(operation)
            """,
            "unresolved call: operation",
            id="unknown-argument",
        ),
        pytest.param(
            """
            @router.get("/")
            async def endpoint(holder: Inject[Holder]) -> None:
                await holder.go()
            """,
            "unresolved call: self._factory",
            id="never-constructed",
        ),
        pytest.param(
            """
            def register(value: object) -> None:
                pass

            register(Holder)

            @router.get("/")
            async def endpoint(holder: Inject[Holder]) -> None:
                await holder.go()
            """,
            "unresolved call: self._factory",
            id="escaped-class",
        ),
        pytest.param(
            """
            class AppProvider(Provider):
                holder = provide(Holder, scope=Scope.APP)

            @router.get("/")
            async def endpoint(holder: Inject[Holder]) -> None:
                await holder.go()
            """,
            "unresolved call: self._factory",
            id="unprovided-dependency",
        ),
        pytest.param(
            """
            class Controller:
                async def cancel(self, request_id: int) -> None:
                    fail()

            @router.get("/")
            async def endpoint() -> None:
                task = asyncio.ensure_future(asyncio.sleep(1))
                task.cancel(1)
            """,
            "unresolved call task.cancel: candidate api.Controller.cancel; annotate",
            id="matching-signature",
        ),
        pytest.param(
            """
            @router.get("/")
            async def endpoint() -> None:
                service = Other()
                try:
                    service = Service()
                except ValueError:
                    pass
                await service.run()
            """,
            "ambiguous call service.run",
            id="try-with-continuing-handler",
        ),
        pytest.param(
            """
            @router.get("/")
            async def endpoint() -> None:
                payload = httpx.get("x").json()
                await payload.run()
            """,
            "ambiguous call payload.run",
            id="untyped-library-result",
        ),
    ],
)
def test_unknown_values_stay_incomplete(
    analyze: Callable[[str], dict[str, Any]], source: str, message: str
) -> None:
    operation = analyze(source)

    assert any(
        item["code"] == "CAN003" and item["message"].startswith(message)
        for item in operation["diagnostics"]
    )
    assert not operation["complete"]


CALLABLES = """
from typing import TypeVar

class Light:
    def towards(self) -> None:
        fail()

class Lamp:
    def towards(self) -> None:
        pass

ResultT = TypeVar("ResultT")
LightOf = Callable[[str], Light]
type Lights = Callable[[str], Light]
type Maker[T] = Callable[[str], T]
LegacyMaker = Callable[[str], ResultT]

def unannotated(name):
    return Light()
"""


@pytest.mark.parametrize(
    ("annotation", "use"),
    [
        ("Callable[[str], Light]", "light_of('x').towards()"),
        ("Callable[[str], Light | None]", "light_of('x').towards()"),
        ("Callable[[str], Light] | None", "light_of('x').towards()"),
        ("LightOf", "light_of('x').towards()"),
        ("Lights", "light_of('x').towards()"),
        ("Maker[Light]", "light_of('x').towards()"),
        ("LegacyMaker[Light]", "light_of('x').towards()"),
        ("Callable[[], list[Light]]", "[item.towards() for item in light_of()]"),
        ("Callable[[str], Awaitable[Light]]", "(await light_of('x')).towards()"),
    ],
)
@pytest.mark.parametrize("argument", ["lambda *names: None", "unannotated"])
def test_calls_of_annotated_callables_have_the_declared_result(
    analyze: Callable[[str], dict[str, Any]], annotation: str, use: str, argument: str
) -> None:
    operation = analyze(
        CALLABLES
        + f"""
async def pick(light_of: {annotation}) -> None:
    {use}

@router.get("/")
async def endpoint() -> None:
    await pick({argument})
"""
    )

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"] == [
        "api.endpoint",
        "api.pick",
        "api.Light.towards",
        "api.fail",
    ]
    assert operation["complete"]


def test_calls_of_unknown_callables_stay_incomplete(
    analyze: Callable[[str], dict[str, Any]],
) -> None:
    operation = analyze(
        CALLABLES
        + """
@router.get("/")
async def endpoint(light_of: LightOf) -> None:
    light_of("x").towards()
"""
    )

    assert [(item["code"], item["message"]) for item in operation["diagnostics"]] == [
        ("CAN001", "api.Missing: api.missing is missing from raises"),
        ("CAN003", "unresolved call: light_of"),
    ]


@pytest.mark.parametrize(
    ("receiver", "message"),
    [
        (
            "httpx.get('x').json()",
            "ambiguous call httpx.get('x').json().towards: candidates "
            "api.Lamp.towards, api.Light.towards; assign it first: "
            "value: Type = httpx.get('x').json()",
        ),
        (
            "payload",
            "ambiguous call payload.towards: candidates "
            "api.Lamp.towards, api.Light.towards; annotate the receiver",
        ),
    ],
)
def test_unknown_receivers_name_a_repair_that_applies(
    analyze: Callable[[str], dict[str, Any]], receiver: str, message: str
) -> None:
    operation = analyze(
        CALLABLES
        + f"""
@router.get("/")
async def endpoint() -> None:
    payload = httpx.get("x").json()
    {receiver}.towards()
"""
    )

    assert [item["message"] for item in operation["diagnostics"]] == [message]


PIPE = """
class Pipe:
    def __init__(self, publish: Callable[[str], None]) -> None:
        self._publish = publish

    def stop(self) -> None:
        self._publish("x")

@router.get("/")
async def endpoint(flag: bool = False) -> None:
"""
DEFINE = "def publish(event: str) -> None: fail()"
USE = "Pipe(publish).stop()"


@pytest.mark.parametrize(
    "block",
    [
        "try:\n    DEFINE\n    USE\nexcept ValueError:\n    raise",
        "try:\n    pass\nexcept ValueError:\n    DEFINE\n    USE",
        "with open('x'):\n    DEFINE\n    USE",
        "if flag:\n    DEFINE\n    USE",
        "if flag:\n    pass\nelse:\n    DEFINE\n    USE",
        "for _ in range(2):\n    DEFINE\n    USE",
        "while flag:\n    DEFINE\n    USE",
        "match flag:\n    case True:\n        DEFINE\n        USE",
    ],
    ids=["try", "handler", "with", "if", "else", "for", "while", "match"],
)
def test_stored_local_function_is_followed_from_a_nested_block(
    analyze: Callable[[str], dict[str, Any]], block: str
) -> None:
    body = block.replace("DEFINE", DEFINE).replace("USE", USE)

    operation = analyze(PIPE + indent(body, "    "))

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][1] == "api.Pipe.stop"
    assert finding["trace"][-1] == "api.fail"
    assert operation["complete"]


def test_local_function_defined_in_two_branches_stays_incomplete(
    analyze: Callable[[str], dict[str, Any]],
) -> None:
    operation = analyze(
        PIPE
        + """
    if flag:
        def publish(event: str) -> None: fail()
    else:
        def publish(event: str) -> None: pass
    Pipe(publish).stop()
"""
    )

    assert [(item["code"], item["message"]) for item in operation["diagnostics"]] == [
        ("CAN003", "unresolved call: self._publish")
    ]


DOCUMENTS = """
class Document:
    def without(self, name: str) -> "Document":
        return self

    def publish(self) -> None:
        fail()

class Draft:
    def without(self, name: str) -> "Draft":
        return self

    def publish(self) -> None:
        pass

def draft() -> Draft:
    return Draft()

def unannotated(value):
    return value

@router.get("/")
async def endpoint() -> None:
    edited(Document(), [])

def edited(document: Document, names: list[str]) -> None:
"""


@pytest.mark.parametrize(
    "edits",
    [
        "if names:\n    document = document.without('x')\n"
        "if len(names) > 1:\n    document = document.without('y')",
        "if names:\n    document = document.without('x')\n"
        "else:\n    document = Document()",
        "if names:\n    document = draft()\n    return",
        "for name in names:\n    document = document.without(name)\n"
        "for name in names:\n    document = document.without(name)",
        "for name in names:\n    label = name.strip()\n    if not label:\n"
        "        continue\n    document = document.without(label)",
        "while names:\n    document = document.without(names.pop())",
        "count = 0\nfor name in names:\n    count += 1\n"
        "    document = document.without(name)",
        "match len(names):\n    case 1:\n        document = document.without('x')\n"
        "    case 2:\n        document = document.without('y')",
    ],
    ids=["ifs", "else", "exit", "loops", "continue", "while", "counter", "match"],
)
def test_reassigned_value_keeps_the_type_every_path_gives(
    analyze: Callable[[str], dict[str, Any]], edits: str
) -> None:
    operation = analyze(DOCUMENTS + indent(f"{edits}\ndocument.publish()", "    "))

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][-2:] == ["api.Document.publish", "api.fail"]
    assert operation["complete"]


@pytest.mark.parametrize(
    "edits",
    [
        "if names:\n    document = draft()",
        "if names:\n    document = document.without('x')\n"
        "else:\n    document = draft()",
        "if names:\n    document = unannotated(document)",
        "if names:\n    [(document := draft()) for _ in names]",
        "for name in names:\n    document = draft()",
        "for name in names:\n    document = draft()\n    if name:\n        break\n"
        "    document = Document()",
        "for name in names:\n    document = draft()\n    if name:\n"
        "        continue\n    document = Document()",
        "helper = Document()\nfor name in names:\n"
        "    document = helper.without(name)\n    helper = unannotated(name)",
        "match len(names):\n    case 1:\n        document = draft()",
    ],
    ids=[
        "branch",
        "else",
        "unannotated",
        "comprehension",
        "loop",
        "break",
        "continue",
        "dependent",
        "match",
    ],
)
def test_reassigned_value_loses_a_type_that_one_path_changes(
    analyze: Callable[[str], dict[str, Any]], edits: str
) -> None:
    operation = analyze(DOCUMENTS + indent(f"{edits}\ndocument.publish()", "    "))

    assert [item["message"] for item in operation["diagnostics"]] == [
        "ambiguous call document.publish: candidates "
        "api.Document.publish, api.Draft.publish; annotate the receiver"
    ]
    assert not operation["complete"]


RECEIVERS = """
class Document:
    def publish(self) -> None:
        fail()

class Draft:
    def publish(self) -> None:
        pass

Work = Callable[[Document], None]

def using(work: Callable[[Document], None]) -> None:
    work(Document())

def aliased(work: Work | None = None) -> None:
    pass

def untyped(work) -> None:
    pass

def variadic(work: Callable[..., None]) -> None:
    pass

class Runner:
    def using(self, name: str, work: Callable[[str, Document], None]) -> None:
        pass

@router.get("/")
async def endpoint() -> None:
    handle(None)

def handle(value: object) -> None:
"""


@pytest.mark.parametrize(
    "body",
    [
        "using(lambda document: document.publish())",
        "using(work=lambda document: document.publish())",
        "aliased(lambda document: document.publish())",
        "Runner().using('x', lambda name, document: document.publish())",
        "match value:\n    case Document() as document:\n        document.publish()",
        "match value:\n    case Document():\n        value.publish()",
        "match value:\n    case [Document() as document, *_]:\n"
        "        document.publish()",
    ],
    ids=["lambda", "keyword", "alias", "method", "capture", "subject", "nested"],
)
def test_receiver_takes_its_type_from_a_callable_parameter_or_class_pattern(
    analyze: Callable[[str], dict[str, Any]], body: str
) -> None:
    operation = analyze(RECEIVERS + indent(body, "    "))

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][-2:] == ["api.Document.publish", "api.fail"]
    assert operation["complete"]


@pytest.mark.parametrize(
    "body",
    [
        "untyped(lambda document: document.publish())",
        "variadic(lambda document: document.publish())",
        "using(lambda item, document: document.publish())",
        "match value:\n    case Document() | Draft() as document:\n"
        "        document.publish()",
        "match value:\n    case Document() as document:\n        pass\n"
        "document.publish()",
    ],
    ids=["unannotated", "ellipsis", "extra-parameter", "alternatives", "after-match"],
)
def test_receiver_stays_unknown_without_a_single_declared_type(
    analyze: Callable[[str], dict[str, Any]], body: str
) -> None:
    operation = analyze(RECEIVERS + indent(body, "    "))

    assert [item["message"] for item in operation["diagnostics"]] == [
        "ambiguous call document.publish: candidates "
        "api.Document.publish, api.Draft.publish; annotate the receiver"
    ]
    assert not operation["complete"]
