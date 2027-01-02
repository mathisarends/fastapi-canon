from collections.abc import Callable
from pathlib import Path
from textwrap import dedent, indent

import pytest

from fastapi_canon.checks import analyze_error_contracts

PRELUDE = """
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, AsyncIterator
from functools import partial
from typing import Annotated, Protocol, TypeVar, Union

import dishka
from dishka import (
    AnyOf, FromComponent, FromDishka, Provider, Scope, WithParents,
    alias, decorate, from_context, provide, provide_all,
)
from fastapi_canon import Error, Feature, Inject, Router

class Full(Exception):
    pass

class Torn(Exception):
    pass

full = Error(error=Full, status=507, code="full", title="Full")
router = Router()
feature = Feature(name="api", routers=[router])

class Store:
    def run(self) -> int:
        return self.load()

    def load(self) -> int:
        return 0

class Disk(Store):
    def load(self) -> int:
        raise Full()

class Flaky(Store):
    def load(self) -> int:
        raise Torn()

class Broken(Disk):
    def load(self) -> int:
        raise Torn()

class Chosen(Disk):
    def __new__(cls) -> Store:
        return pick()

class Port(Protocol):
    def load(self) -> int: ...

class AbstractStore(ABC):
    def run(self) -> int:
        return self.load()

    @abstractmethod
    def load(self) -> int: ...

class PortDisk(AbstractStore):
    def load(self) -> int:
        raise Full()

class PortFlaky(AbstractStore):
    def run(self) -> int:
        raise Torn()

    def load(self) -> int:
        raise Torn()

Stored = AnyOf[Store, Flaky]
DEBUG = True
T = TypeVar("T", bound=Store)

def read(store: Store) -> int:
    return store.load()

def serve(store: Inject[Store]) -> int:
    return store.load()

def wrap(store: Store) -> Store:
    return Flaky()

class Service:
    def __init__(self, store: Store) -> None:
        self.store = store

def pick() -> Store:
    return Flaky()

def make_port() -> Port:
    return PortDisk()
"""

INJECTED = "store: Inject[Store]"
BOUND = "store = provide(Disk, provides=Store)"
TORN = ["CAN002 api.Torn: no Error mapping in raises or the application catalog"]

type Raised = Callable[..., list[str]]


@pytest.fixture
def raised(tmp_path: Path) -> Raised:
    def analyze(
        members: str,
        body: str = "store.load()",
        *,
        parameter: str = INJECTED,
        extra: str = "",
    ) -> list[str]:
        source = "\n".join(
            [
                dedent(PRELUDE),
                "class Stores(Provider):",
                "    scope = Scope.APP",
                indent(members, "    "),
                extra,
                "@router.get('/', raises=[full])",
                f"def endpoint(flag: bool, {parameter}) -> None:",
                indent(body, "    "),
            ]
        )
        (tmp_path / "api.py").write_text(source, encoding="utf-8")
        [operation] = analyze_error_contracts([tmp_path]).operations
        return [f"{item.code} {item.message}" for item in operation.diagnostics]

    return analyze


@pytest.mark.parametrize(
    ("members", "parameter"),
    [
        pytest.param(BOUND, INJECTED, id="plain"),
        pytest.param(BOUND, "store: FromDishka[Store]", id="dishka-marker"),
        pytest.param(
            "store = provide(PortDisk, provides=Port)",
            "store: Inject[Port]",
            id="protocol",
        ),
        pytest.param(
            "store = provide(PortDisk, provides=AbstractStore)",
            "store: Inject[AbstractStore]",
            id="abstract",
        ),
        pytest.param("store = provide(Disk)", "store: Inject[Disk]", id="itself"),
        pytest.param(
            "disk = provide(Disk)\nstore = alias(source=Disk, provides=Store)",
            INJECTED,
            id="alias",
        ),
        pytest.param(
            "@provide\ndef store(self) -> Store:\n    return Disk()",
            INJECTED,
            id="factory",
        ),
        pytest.param(
            "@provide\nasync def store(self) -> AsyncIterator[Store]:\n"
            "    disk = Disk()\n    yield disk",
            INJECTED,
            id="generator-factory",
        ),
    ],
)
def test_sole_binding_names_the_class(
    raised: Raised, members: str, parameter: str
) -> None:
    assert raised(members, parameter=parameter) == []


def test_inherited_methods_call_the_bound_class(raised: Raised) -> None:
    assert raised(BOUND, "store.run()") == []


def test_concrete_methods_of_an_abstract_class_call_the_bound_class(
    raised: Raised,
) -> None:
    members = "store = provide(PortDisk, provides=AbstractStore)"

    assert raised(members, "store.run()", parameter="store: Inject[AbstractStore]") == (
        []
    )


def test_registrations_of_other_types_keep_the_binding(raised: Raised) -> None:
    members = [
        BOUND,
        "port = provide(staticmethod(make_port))",
        "other = provide(PortDisk, provides=AnyOf[PortDisk, AbstractStore])",
    ]

    assert raised("\n".join(members)) == []


@pytest.mark.parametrize(
    "members",
    [
        pytest.param("other = provide(PortDisk)", id="no-binding"),
        pytest.param("store = provide(Disk, provides=AnyOf[Store, Disk])", id="any-of"),
        pytest.param("store = provide(Chosen, provides=Store)", id="custom-new"),
        pytest.param(
            "disk = provide(Broken, provides=Disk)\n"
            "store = alias(source=Disk, provides=Store)",
            id="alias-of-a-bound-class",
        ),
    ],
)
def test_overrides_are_followed_without_a_known_class(
    raised: Raised, members: str
) -> None:
    assert raised(members) == TORN


@pytest.mark.parametrize(
    "other",
    [
        "other = provide(Flaky, provides=Store)",
        "other = provide(Flaky, provides=Store, scope=Scope.REQUEST)",
        "other = provide(Flaky, provides=AnyOf[Store, Flaky])",
        "other = provide(Flaky, provides=Stored)",
        "other = provide(WithParents[Flaky])",
        "other = provide_all(Store, Flaky)",
        "other = provide(pick)",
        "other = provide(staticmethod(pick))",
        "other = provide(Service, recursive=True)",
        "@dishka.decorate\ndef wrap(self, store: Store) -> Store:\n    return Flaky()",
        "@provide\nasync def other(self) -> AsyncIterable[Store]:\n    yield Flaky()",
        "@decorate\ndef wrap(self, store: T) -> T:\n    return Flaky()",
        "other = from_context(Store)",
        "other = from_context(provides=Store)",
        "if DEBUG:\n    other = provide(Flaky, provides=Store)",
        "@decorate\ndef wrap(self, store: Store) -> Store:\n    return Flaky()",
    ],
)
def test_overrides_are_followed_when_a_second_registration_supplies_the_type(
    raised: Raised, other: str
) -> None:
    assert raised(f"{BOUND}\n{other}") == TORN


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(
            "class Others(Provider):\n    store = provide(Flaky, provides=Store)",
            id="provider",
        ),
        pytest.param(
            "class Others(Provider):\n    component = 'other'\n"
            "    store = provide(Flaky, provides=Store)",
            id="component",
        ),
        pytest.param(
            "others = Provider(scope=Scope.APP)\nothers.provide(Flaky, provides=Store)",
            id="instance",
        ),
        pytest.param(
            "others = Provider(scope=Scope.APP)\nothers.decorate(wrap)",
            id="instance-decorator",
        ),
        pytest.param(
            "def register(provider: Provider, source: type[Store]) -> None:\n"
            "    provider.provide(source)",
            id="unreadable",
        ),
        pytest.param(
            "def register(provider: Provider, Port: type[Store]) -> None:\n"
            "    provider.provide(Flaky, provides=Port)",
            id="shadowed-name",
        ),
        pytest.param(
            "scoped = partial(provide, scope=Scope.APP)\n"
            "class Others(Provider):\n    store = scoped(Flaky, provides=Store)",
            id="wrapped-provide",
        ),
        pytest.param(
            "Key = Union[Store, 'Key']\n"
            "class Others(Provider):\n    store = provide(Flaky, provides=Key)",
            id="recursive-alias",
        ),
    ],
)
def test_overrides_are_followed_when_another_provider_can_supply_the_type(
    raised: Raised, extra: str
) -> None:
    parameter = "store: Inject[Annotated[Store, FromComponent('other')]]"

    assert raised(BOUND, extra=extra) == TORN
    assert raised(BOUND, extra=extra, parameter=parameter) == TORN


@pytest.mark.parametrize(
    "members",
    [
        "store = provide(Chosen, provides=Store)",
        "@provide\ndef store(self) -> Store:\n    return Chosen()",
        f"{BOUND}\nother = provide(Flaky, provides=Key)",
    ],
)
@pytest.mark.parametrize(
    "condition",
    [
        "if DEBUG:\n    from api import Flaky as Chosen, Store as Key\n"
        "else:\n    from api import Disk as Chosen, Disk as Key",
        "if DEBUG:\n    Chosen, Key = Flaky, Store\nChosen = Disk\nKey = Disk",
        "Chosen = Disk\nKey = Disk\ntry:\n    import redis\n"
        "    Chosen = Flaky\n    Key = Store\nexcept ImportError:\n    pass",
    ],
    ids=["imports", "assignments", "try"],
)
def test_overrides_are_followed_for_names_bound_more_than_once(
    raised: Raised, tmp_path: Path, condition: str, members: str
) -> None:
    (tmp_path / "choice.py").write_text(
        f"from api import DEBUG, Disk, Flaky, Store\n{condition}\n", encoding="utf-8"
    )
    extra = "from choice import Chosen, Key"

    assert raised(members, extra=extra) == TORN


@pytest.mark.parametrize(
    "body",
    [
        "if DEBUG:\n    return Disk()\nreturn Flaky()",
        "return pick()",
        "store = Disk()\nstore = pick()\nreturn store",
    ],
)
def test_overrides_are_followed_for_uncertain_factories(
    raised: Raised, body: str
) -> None:
    factory = f"@provide\ndef store(self) -> Store:\n{indent(body, '    ')}"

    assert raised(factory) == TORN


@pytest.mark.parametrize(
    ("body", "parameter"),
    [
        pytest.param("store.load()", "store: Store", id="ordinary-parameter"),
        pytest.param("read(store)", INJECTED, id="helper"),
        pytest.param("serve(pick())", "other: int", id="called-directly"),
        pytest.param("if flag:\n    store = pick()\nstore.load()", INJECTED, id="if"),
        pytest.param(
            "for _ in range(2):\n    store.load()\n    store = pick()",
            INJECTED,
            id="loop",
        ),
    ],
)
def test_overrides_are_followed_outside_the_injected_parameter(
    raised: Raised, body: str, parameter: str
) -> None:
    assert raised(BOUND, body, parameter=parameter) == TORN
