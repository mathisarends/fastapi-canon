import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

PRELUDE = """
from fastapi_canon import Router, Error, Feature

class Missing(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
feature = Feature(name='api', routers=[router], raises=[missing])

def fail() -> None:
    raise Missing()
"""

ENDPOINT = """
@router.get('/')
async def endpoint() -> None:
{body}
"""


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[..., dict[str, dict[str, Any]]]:
    def run(
        body: str, source: str = "", root: Path | None = None
    ) -> dict[str, dict[str, Any]]:
        directory = root or tmp_path / "service"
        directory.mkdir(parents=True, exist_ok=True)
        endpoint = ENDPOINT.format(body=_indent(body))
        (directory / "api.py").write_text(
            dedent(PRELUDE) + dedent(source) + endpoint, encoding="utf-8"
        )
        canon_cli.main(["check", "errors", str(directory), "--format", "json"])
        report: dict[str, Any] = json.loads(capsys.readouterr().out)["applications"][0][
            "report"
        ]
        return {item["function"]: item for item in report["operations"]}

    return run


def test_declared_external_package_resolves_without_being_installed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "api.py").write_text(
        dedent(PRELUDE)
        + dedent("""
        import absent_media

        class Player:
            def __init__(self) -> None:
                self.pipeline = absent_media.Pipeline()

            def stop(self) -> None:
                self.pipeline.set_state(absent_media.State.NULL)
                fail()

        @router.post('/stop')
        async def stop() -> None:
            Player().stop()
        """),
        encoding="utf-8",
    )
    arguments = ["check", "errors", str(tmp_path), "--format", "json"]

    def codes(*options: str) -> list[str]:
        canon_cli.main([*arguments, *options])
        report = json.loads(capsys.readouterr().out)["applications"][0]["report"]
        return [item["code"] for item in report["operations"][0]["diagnostics"]]

    assert codes() == ["CAN001", "CAN003"]
    assert codes("--external", "absent_media") == ["CAN001"]


def test_external_package_in_the_source_roots_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "api.py").write_text(dedent(PRELUDE), encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        canon_cli.main(["check", "errors", str(tmp_path), "--external", "api"])

    assert error.value.code == 2
    assert "external packages are in the source roots: api" in capsys.readouterr().err


def _indent(body: str) -> str:
    return "\n".join(f"    {line}" for line in dedent(body).strip().splitlines())


def _messages(operation: dict[str, Any]) -> list[tuple[str, str]]:
    return [(item["code"], item["message"]) for item in operation["diagnostics"]]


@pytest.mark.parametrize(
    "body",
    [
        "compare_digest(b'a', b'b')",
        "json.dumps({'a': 1}, indent=2).encode()",
        "datetime.now(UTC).isoformat()",
        "','.join(['a', f'{1}']).upper()",
        "len([1, 2])",
        "Response(id=1)",
        "Stamp(value=1)",
    ],
)
def test_library_calls_raise_no_application_errors(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str
) -> None:
    source = """
    import json
    from dataclasses import dataclass
    from datetime import UTC, datetime
    from hmac import compare_digest
    from pydantic import BaseModel

    class Response(BaseModel):
        id: int

    @dataclass(frozen=True)
    class Stamp:
        value: int
    """

    operation = analyze(body, source)["api.endpoint"]

    assert _messages(operation) == []
    assert operation["complete"]


def test_typed_library_receivers_and_fields_are_external(
    analyze: Callable[..., dict[str, dict[str, Any]]],
) -> None:
    source = """
    from pydantic import BaseModel, SecretStr

    class Settings(BaseModel):
        token: SecretStr

    class Verifier:
        def __init__(self, settings: Settings) -> None:
            self._settings = settings

        def verify(self) -> str:
            return self._settings.token.get_secret_value().strip()

    def check(verifier: Verifier) -> str:
        return verifier.verify()
    """

    operation = analyze("check(Verifier(Settings(token='x')))", source)["api.endpoint"]

    assert operation["complete"]


@pytest.mark.parametrize("environment", [".venv", "venv"])
def test_installed_dependencies_can_live_under_the_project_root(
    analyze: Callable[..., dict[str, dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
) -> None:
    root = tmp_path / "service"
    venv = root / environment
    packages = venv / "Lib/site-packages"
    package = packages / "installed_lib"
    package.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = python\n", encoding="utf-8")
    (package / "__init__.py").write_text(
        "raise AssertionError('imported')\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(packages))
    operation = analyze("Client()", "from installed_lib import Client")["api.endpoint"]
    assert operation["complete"]
    assert _messages(operation) == []


def test_nested_import_path_does_not_make_project_code_external(
    analyze: Callable[..., dict[str, dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "service/src"
    source.mkdir(parents=True)
    (source / "local_lib.py").write_text("class Client: pass\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(source))
    operation = analyze("Client()", "from local_lib import Client")["api.endpoint"]
    assert not operation["complete"]
    assert [code for code, _ in _messages(operation)] == ["CAN003"]


def test_attributes_assigned_by_base_constructors_keep_their_type(
    analyze: Callable[..., dict[str, dict[str, Any]]],
) -> None:
    source = """
    from abc import ABC
    from pydantic import SecretStr

    class Base(ABC):
        def __init__(self, token: SecretStr) -> None:
            self._token = token

    class Verifier(Base):
        def __init__(self, token: SecretStr) -> None:
            super().__init__(token)

        def verify(self) -> str:
            return self._token.get_secret_value()

    def check(verifier: Verifier) -> str:
        return verifier.verify()
    """

    operation = analyze("check(Verifier(SecretStr('x')))", source)["api.endpoint"]

    assert ("CAN003", "unresolved call: self._token.get_secret_value") not in (
        _messages(operation)
    )


@pytest.mark.parametrize(
    "body",
    [
        "sorted([3, 1], key=lambda item: fail())",
        "list(map(helper, [1]))",
        "Holder(value=1)",
    ],
    ids=["lambda", "function", "post-init"],
)
def test_application_code_called_by_libraries_is_followed(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str
) -> None:
    source = """
    from pydantic import BaseModel

    def helper(value: int) -> int:
        fail()
        return value

    class Holder(BaseModel):
        value: int

        def model_post_init(self, context: object) -> None:
            fail()
    """

    operation = analyze(body, source)["api.endpoint"]

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][-1] == "api.fail"


CLASS_ARGUMENTS = """
import asyncio
import dataclasses
import logging
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import cast

from pydantic import TypeAdapter

@dataclass(frozen=True)
class Home:
    rooms: int = 1

    def __post_init__(self) -> None:
        fail()

class Builder:
    def __init__(self, factory: Callable[[], Home]) -> None:
        self._factory = factory

    def build(self) -> Home:
        return self._factory()

def create(factory: type[Home]) -> Home:
    return factory()

def call(factory: Callable[[], Home]) -> Home:
    return factory()

def describe(kind: type[Home]) -> str:
    return kind.__name__

def reject(kind: type[Exception]) -> None:
    raise kind()
"""


@pytest.mark.parametrize(
    "body",
    [
        "isinstance('x', Home)",
        "issubclass(str, Home)",
        "{Home: 1}.get(Home)",
        "cast(Home, 'x')",
        "logging.info('%s', Home)",
        "dataclasses.fields(Home)",
        "list(map(str, Home))",
        "describe(Home)",
    ],
)
def test_classes_passed_as_values_are_not_constructed(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str
) -> None:
    operation = analyze(body, CLASS_ARGUMENTS)["api.endpoint"]

    assert operation["diagnostics"] == []


@pytest.mark.parametrize(
    "body",
    [
        "httpx.unlisted(fetch)",
        "httpx.unlisted(anything=fetch)",
        "httpx.unlisted(refresh)",
        "httpx.unlisted(Worker().run)",
        "httpx.unlisted(Worker())",
        "httpx.Client().unlisted(fetch)",
        "asyncio.to_thread(print, fetch)",
    ],
    ids=[
        "function",
        "keyword",
        "coroutine-function",
        "bound-method",
        "callable-instance",
        "library-method",
        "other-position",
    ],
)
def test_functions_are_followed_into_every_library_call(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str
) -> None:
    source = """
    import asyncio
    import httpx

    def fetch() -> None:
        fail()

    async def refresh() -> None:
        fail()

    class Worker:
        def run(self) -> None:
            fail()

        def __call__(self) -> None:
            fail()
    """

    operation = analyze(body, source)["api.endpoint"]

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][-1] == "api.fail"


@pytest.mark.parametrize(
    "body",
    [
        "list(map(Home, [1]))",
        "sorted([1], key=Home)",
        "partial(Home)()",
        "defaultdict(Home)",
        "field(default_factory=Home)",
        "await asyncio.to_thread(Home)",
        "await asyncio.get_running_loop().run_in_executor(None, Home)",
        "ThreadPoolExecutor().submit(Home)",
        "TypeAdapter(Home).validate_python({})",
        "create(Home)",
        "call(Home)",
        "Builder(Home).build()",
        "reject(Missing)",
    ],
)
def test_classes_are_constructed_where_the_callee_calls_them(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str
) -> None:
    operation = analyze(body, CLASS_ARGUMENTS)["api.endpoint"]

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert operation["complete"]


@pytest.mark.parametrize(
    "body", ["Request(title='x')", "Request.model_validate({'title': 'x'})"]
)
def test_decorated_hooks_of_library_bases_are_followed(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str
) -> None:
    source = """
    from pydantic import BaseModel, field_validator

    class Request(BaseModel):
        title: str

        @field_validator("title")
        @classmethod
        def strip(cls, value: str) -> str:
            if not value:
                fail()
            return value.strip()
    """

    operation = analyze(body, source)["api.endpoint"]

    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN001"
    assert finding["trace"][-2:] == ["api.Request.strip", "api.fail"]


def test_library_dependencies_are_external(
    analyze: Callable[..., dict[str, dict[str, Any]]],
) -> None:
    source = """
    from typing import Annotated
    from fastapi import Depends
    from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

    bearer = HTTPBearer(auto_error=False)

    @router.get('/me')
    async def me(
        credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    ) -> str:
        return credentials.scheme.lower()
    """

    operations = analyze("return None", source)

    assert operations["api.me"]["complete"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("missing_package.run()", "unresolved call: missing_package.run"),
        (
            "getattr(Service(), 'r' + 'un')()",
            "unresolved call: getattr(Service(), 'r' + 'un')",
        ),
        (
            "json.loads('{}').run()",
            "unresolved call json.loads('{}').run: candidate api.Service.run; "
            "assign it first: value: Service = json.loads(...)",
        ),
    ],
    ids=["not-importable", "dynamic-builtin", "application-method-on-result"],
)
def test_unknown_or_dynamic_targets_stay_incomplete(
    analyze: Callable[..., dict[str, dict[str, Any]]], body: str, message: str
) -> None:
    source = """
    import json
    import missing_package

    class Service:
        def run(self) -> None:
            fail()
    """

    operation = analyze(body, source)["api.endpoint"]

    assert ("CAN003", message) in _messages(operation)
    assert not operation["complete"]


def test_packages_overlapping_a_scanned_root_are_not_external(
    analyze: Callable[..., dict[str, dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "site" / "shop"
    (package / "billing").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "billing" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    source = """
    from shop.orders import place
    """

    operation = analyze("place()", source, root=package / "billing")["api.endpoint"]

    assert _messages(operation) == [("CAN003", "unresolved call: place")]
