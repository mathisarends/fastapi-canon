from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks import ContractReport, analyze_error_contracts

PRELUDE = """
from contextvars import ContextVar
from typing import Generic, TypeVar

from fastapi_canon import Error, Feature, Router

class Missing(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
feature = Feature(name="api", routers=[router], raises=[missing])

class Store:
    def load(self) -> int:
        return 1

class Disk(Store):
    def load(self) -> int:
        raise Missing()

class Memory(Store):
    pass
"""


def analyze(tmp_path: Path, source: str) -> ContractReport:
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")
    return analyze_error_contracts([tmp_path])


def findings(report: ContractReport) -> list[tuple[str, tuple[str, ...]]]:
    return [
        (item.code, item.trace)
        for operation in report.operations
        for item in operation.diagnostics
    ]


def test_fields_assigned_as_a_tuple_keep_their_types(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
class Report:
    def __init__(self, store: Disk, name: str) -> None:
        self.store, self.name = store, name

    def run(self) -> int:
        return self.store.load()

@router.get('/')
def endpoint() -> int:
    return Report(Disk(), "weekly").run()
""",
    )

    assert findings(report) == [
        ("CAN001", ("api.endpoint", "api.Report.run", "api.Disk.load"))
    ]


def test_unpacked_call_results_do_not_type_fields(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
def parts():
    return Disk(), "weekly"

class Report:
    def __init__(self) -> None:
        self.store, self.name = parts()

    def run(self) -> int:
        return self.store.load()

@router.get('/')
def endpoint() -> int:
    return Report().run()
""",
    )

    assert [code for code, _ in findings(report)] == ["CAN003"]


@pytest.mark.parametrize(
    "call",
    [
        "store: Store = Disk(); store.load()",
        "Report(Disk()).run()",
    ],
)
def test_receiver_typed_as_the_base_follows_overrides(
    tmp_path: Path, call: str
) -> None:
    report = analyze(
        tmp_path,
        f"""
class Report:
    def __init__(self, store: Store) -> None:
        self.store = store

    def run(self) -> int:
        return self.store.load()

@router.get('/')
def endpoint() -> None:
    {call}
""",
    )

    [(code, trace)] = findings(report)
    assert code == "CAN001"
    assert trace[-1] == "api.Disk.load"


def test_explicit_base_call_skips_sibling_overrides(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
class Archive(Store):
    def load(self) -> int:
        return Store.load(self)

@router.get('/')
def endpoint() -> int:
    return Archive().load()
""",
    )

    assert findings(report) == []


@pytest.mark.parametrize(
    ("declaration", "read"),
    [
        ('current: ContextVar[Disk] = ContextVar("current")', "current.get()"),
        ('current: ContextVar[Disk | None] = ContextVar("current")', "current.get()"),
        ('current: ContextVar[Disk] = ContextVar("current")', "current.get(None)"),
    ],
)
def test_context_variable_returns_its_declared_type(
    tmp_path: Path, declaration: str, read: str
) -> None:
    report = analyze(
        tmp_path,
        f"""
{declaration}

@router.get('/')
def endpoint() -> None:
    disk = {read}
    disk.load()
""",
    )

    assert findings(report) == [("CAN001", ("api.endpoint", "api.Disk.load"))]


def test_context_variable_without_a_type_stays_incomplete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
current = ContextVar("current")

@router.get('/')
def endpoint() -> None:
    disk = current.get()
    disk.load()
""",
    )

    assert [code for code, _ in findings(report)] == ["CAN003"]


def test_annotated_class_variable_is_constructed(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
@router.get('/')
def endpoint() -> None:
    factory: type[Disk] = Disk
    factory().load()
""",
    )

    assert findings(report) == [("CAN001", ("api.endpoint", "api.Disk.load"))]


def test_class_typed_parameter_constructs_scanned_subclasses(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
class Sealed(Store):
    def __init__(self) -> None:
        raise Missing()

@router.get('/')
def endpoint(factory: type[Store]) -> None:
    factory()
""",
    )

    assert findings(report) == [("CAN001", ("api.endpoint", "api.Sealed.__init__"))]


CACHES = {
    "parameter list": "class Cache[S: Store]:",
    "type variable": 'S = TypeVar("S", bound=Store)\nclass Cache(Generic[S]):',
}


@pytest.mark.parametrize("header", CACHES.values(), ids=CACHES.keys())
@pytest.mark.parametrize(
    ("injected", "expected"),
    [
        (
            "DiskCache",
            [("CAN001", ("api.endpoint", "api.Cache.read", "api.Disk.load"))],
        ),
        ("MemoryCache", []),
    ],
)
def test_generic_base_uses_the_type_argument_of_the_subclass(
    tmp_path: Path,
    header: str,
    injected: str,
    expected: list[tuple[str, tuple[str, ...]]],
) -> None:
    report = analyze(
        tmp_path,
        f"""
{header}
    def __init__(self) -> None:
        self._stores: dict[str, S] = {{}}

    def read(self, name: str) -> None:
        store = self._stores.get(name)
        if store is not None:
            store.load()

class DiskCache(Cache[Disk]): ...

class MemoryCache(Cache[Memory]): ...

@router.get('/')
def endpoint(cache: {injected}) -> None:
    cache.read("weekly")
""",
    )

    assert findings(report) == expected


def test_generic_base_returns_the_type_argument_of_the_subclass(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        """
class Cache[S: Store]:
    def first(self) -> S:
        raise NotImplementedError

class Layer[T: Store](Cache[T]): ...

class DiskCache(Layer[Disk]): ...

@router.get('/')
def endpoint(cache: DiskCache) -> None:
    cache.first().load()
""",
    )

    assert findings(report) == [("CAN001", ("api.endpoint", "api.Disk.load"))]
