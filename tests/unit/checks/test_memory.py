from collections.abc import Mapping
from contextvars import Context
from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks.contracts import ContractReport, analyze_error_contracts
from fastapi_canon.checks.memory import (
    Input,
    Memory,
    ProjectFact,
    Recall,
    Result,
    Topic,
)
from fastapi_canon.checks.scan import retain_syntax
from fastapi_canon.checks.source import SourceIndex

_FILES = {
    "errors.py": """
        class Missing(Exception): pass
        class Conflict(Exception): pass
    """,
    "ports.py": """
        from typing import Protocol
        class Jobs(Protocol):
            async def find(self) -> None: ...
    """,
    "adapters.py": """
        from errors import Conflict, Missing
        class SqlJobs:
            async def find(self) -> None: raise Missing()
        class CachedJobs:
            async def find(self) -> None: raise Conflict()
    """,
    "providers.py": """
        from adapters import CachedJobs, SqlJobs
        from dishka import Provider, Scope, provide
        from ports import Jobs
        class JobsProvider(Provider):
            scope = Scope.REQUEST
            jobs = provide(SqlJobs, provides=Jobs)
    """,
    "clock.py": """
        class Clock:
            def now(self) -> None: pass
    """,
    "service.py": """
        from clock import Clock
        from ports import Jobs
        class JobService:
            def __init__(self, jobs: Jobs, clock: Clock) -> None:
                self._jobs = jobs
                self._clock = clock
            async def run(self) -> None:
                self._clock.now()
                await self._jobs.find()
    """,
    "api.py": """
        from fastapi_canon import Inject, Router
        from service import JobService
        router = Router()
        @router.get("/")
        async def show(service: Inject[JobService]) -> None:
            await service.run()
    """,
}


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        pytest.param({}, {"Missing"}, id="nothing"),
        pytest.param(
            {"adapters.py": ("raise Missing()", "raise Missing() from None")},
            {"Missing"},
            id="equivalent-body",
        ),
        pytest.param(
            {"adapters.py": ("raise Missing()", "pass")}, set(), id="empty-body"
        ),
        pytest.param(
            {"providers.py": ("provide(SqlJobs", "provide(CachedJobs")},
            {"Conflict"},
            id="other-implementation",
        ),
        pytest.param(
            {"providers.py": ("provides=Jobs", "provides=Provider")},
            {"Conflict", "Missing"},
            id="no-binding",
        ),
        pytest.param(
            {
                "clock.py": (
                    "def now(self) -> None: pass",
                    "def later(self) -> None: pass",
                )
            },
            {"Missing"},
            id="renamed-method",
        ),
        pytest.param(
            {"clock.py": ("def now(self) -> None: pass", "now = None")},
            {"Missing"},
            id="method-replaced-by-value",
        ),
        pytest.param(
            {"errors.py": ("class Missing(Exception)", "class Missing(Conflict)")},
            None,
            id="other-base",
        ),
        pytest.param(
            {"errors.py": ("class Missing", "class Absent")},
            None,
            id="renamed-error",
        ),
    ],
)
def test_error_check_in_a_worker_matches_a_fresh_run(
    tmp_path: Path,
    edits: Mapping[str, tuple[str, str]],
    expected: set[str] | None,
) -> None:
    _write(tmp_path, _FILES)
    with retain_syntax():
        original = _check(tmp_path)
        assert _raised(original) == {"Missing"}
        _write(
            tmp_path,
            {name: _FILES[name].replace(*edit) for name, edit in edits.items()},
        )
        report = _check(tmp_path)
        assert report == Context().run(_check, tmp_path)
        assert expected is None or _raised(report) == expected
        _write(tmp_path, _FILES)
        assert _check(tmp_path) == original


def test_error_check_in_a_worker_follows_added_and_removed_modules(
    tmp_path: Path,
) -> None:
    files = {
        **_FILES,
        "api.py": _FILES["api.py"].replace("service import", "jobs import"),
    }
    _write(tmp_path, files)
    with retain_syntax():
        unresolved = _check(tmp_path)
        assert unresolved.incomplete == 1
        _write(tmp_path, {"jobs.py": "from service import JobService"})
        assert _raised(_check(tmp_path)) == {"Missing"}
        (tmp_path / "jobs.py").unlink()
        assert _check(tmp_path) == unresolved


def test_error_check_in_a_worker_notices_a_class_with_an_unknown_base(
    tmp_path: Path,
) -> None:
    _write(tmp_path, {**_FILES, "providers.py": ""})
    with retain_syntax():
        assert _check(tmp_path).incomplete == 0
        unknown = """
            from absent import Base
            class Late(Base): pass
            attempts = 1
            attempts = 2
        """
        _write(tmp_path, {"late.py": unknown})
        report = _check(tmp_path)
        assert report.incomplete == 1
        assert report == Context().run(_check, tmp_path)


def test_error_check_in_a_worker_notices_a_second_provider_of_a_class(
    tmp_path: Path,
) -> None:
    files = {
        "errors.py": _FILES["errors.py"],
        "stores.py": """
            from errors import Conflict, Missing
            class Store:
                def load(self) -> None: pass
            class Disk(Store):
                def load(self) -> None: raise Missing()
            class Flaky(Store):
                def load(self) -> None: raise Conflict()
        """,
        "providers.py": """
            from dishka import Provider, Scope, provide
            from stores import Disk, Store
            class Stores(Provider):
                scope = Scope.APP
                store = provide(Disk, provides=Store)
        """,
        "api.py": """
            from fastapi_canon import Inject, Router
            from stores import Store
            router = Router()
            @router.get("/")
            async def show(store: Inject[Store]) -> None:
                store.load()
        """,
    }
    _write(tmp_path, files)
    with retain_syntax():
        original = _check(tmp_path)
        assert _raised(original) == {"Missing"}
        second = """
            from dishka import Provider, Scope, provide
            from stores import Flaky, Store
            class Late(Provider):
                scope = Scope.APP
                store = provide(Flaky, provides=Store)
        """
        _write(tmp_path, {"late.py": second})
        report = _check(tmp_path)
        assert _raised(report) == {"Conflict", "Missing"}
        assert report == Context().run(_check, tmp_path)
        (tmp_path / "late.py").unlink()
        assert _check(tmp_path) == original


def test_implementers_change_with_the_modules_read_to_find_them(
    tmp_path: Path,
) -> None:
    fact = ProjectFact(Topic.IMPLEMENTERS, "ports.Jobs")
    _write(tmp_path, {"ports.py": _FILES["ports.py"]})
    alone = SourceIndex.read([tmp_path])
    _write(tmp_path, {"late.py": "from absent import Base\nclass Late(Base): pass"})
    extended = SourceIndex.read([tmp_path])
    assert alone.implementers("ports.Jobs") == extended.implementers("ports.Jobs")
    assert alone.fingerprint(fact) != extended.fingerprint(fact)


def test_recall_returns_results_until_an_input_changes() -> None:
    fact = ProjectFact(Topic.SUBCLASSES, "app.Job")
    state: dict[Input, object] = {"app.jobs": 1, "app.users": 1, fact: ()}
    memory = Memory()
    first = Recall(memory, state.get)
    assert first.get("jobs") is None
    jobs = Result(frozenset({"app.jobs", fact}), "jobs")
    users = Result(frozenset({"app.users"}), "users")
    first.store("jobs", jobs)
    first.store("users", users)
    first.commit()
    state[fact] = ("app.PrintJob",)
    second = Recall(memory, state.get)
    assert second.get("jobs") is None
    assert second.get("users") is users


def _check(root: Path) -> ContractReport:
    return analyze_error_contracts([root])


def _raised(report: ContractReport) -> set[str]:
    return {
        diagnostic.message.partition(":")[0].removeprefix("errors.")
        for operation in report.operations
        for diagnostic in operation.diagnostics
        if diagnostic.code == "CAN002"
    }


def _write(root: Path, files: Mapping[str, str]) -> None:
    for name, body in files.items():
        (root / name).write_text(dedent(body), encoding="utf-8")
