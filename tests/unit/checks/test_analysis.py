import shutil
from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks import (
    ContractReport,
    analyze_error_contracts,
)
from fastapi_canon.checks.cli import main as check_errors_main
from fastapi_canon.checks.source import (
    SourceDefinition,
    SourceIndex,
    SymbolEnvironment,
)
from fastapi_canon.errors import ConfigurationError

PRELUDE = """
from fastapi_canon import Error, Feature
from fastapi_canon import Router

class Missing(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
feature = Feature(name="api", routers=[router], raises=[missing])
"""


def analyze(tmp_path: Path, source: str, **modules: str) -> ContractReport:
    (tmp_path / "api.py").write_text(dedent(source), encoding="utf-8")
    for name, content in modules.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(content), encoding="utf-8")
    return analyze_error_contracts([tmp_path])


def codes(report: ContractReport) -> list[str]:
    return [
        item.code for operation in report.operations for item in operation.diagnostics
    ]


def test_missing_contract_has_call_path_and_raise_location(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Service:
    async def complete(self) -> None:
        raise Missing()

@router.post('/completion')
async def complete(service: Service) -> None:
    await service.complete()
""",
    )
    assert codes(report) == ["CAN001"]
    (diagnostic,) = report.operations[0].diagnostics
    assert diagnostic.trace == ("api.complete", "api.Service.complete")
    assert "missing" in diagnostic.message
    assert (tmp_path / "api.py").read_text().splitlines()[
        diagnostic.line - 1
    ].strip() == "raise Missing()"


def test_main_guard_does_not_change_imported_router_declarations(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app)
else:
    imported = Router(raises=[missing])

@imported.get("/")
def endpoint() -> None:
    raise Missing()
""",
    )
    assert len(report.operations) == 1
    assert not codes(report)


def test_module_conditions_report_their_own_lines(tmp_path: Path) -> None:
    source = (
        PRELUDE
        + """
if enabled:
    first = Router()
if __name__ == "special":
    second = Router()

@router.get("/")
def endpoint() -> None: pass
"""
    )
    report = analyze(tmp_path, source)
    lines = source.splitlines()
    assert codes(report) == ["CAN003", "CAN003"]
    assert [lines[item.line - 1] for item in report.operations[0].diagnostics] == [
        "if enabled:",
        'if __name__ == "special":',
    ]


@pytest.mark.parametrize("error", ["ValueError", "Missing"])
def test_local_raised_helper_uses_its_annotated_result(
    tmp_path: Path, error: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
@router.get("/")
def endpoint() -> None:
    def fail(message: str) -> {error}:
        return {error}(message)
    raise fail("empty")
""",
    )
    assert report.operations[0].complete
    assert codes(report) == (["CAN001"] if error == "Missing" else [])


@pytest.mark.parametrize(
    "annotation",
    ["Conflict | Missing", "Union[Conflict, Missing]", '"Conflict | Missing"'],
)
def test_raised_union_reports_only_the_undeclared_member(
    tmp_path: Path, annotation: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
from typing import Union

class Conflict(Exception): pass
conflict = Error(error=Conflict, status=409, code="conflict")

def failure(flag: bool) -> {annotation}: ...

@router.get("/partial", raises=[missing])
def partial() -> None:
    raise failure(True)

@router.get("/declared", raises=[missing, conflict])
def declared() -> None:
    raise failure(False)
""",
    )
    partial, declared = report.operations
    assert partial.complete and declared.complete
    assert codes(report) == ["CAN001"]
    assert "api.Conflict" in partial.diagnostics[0].message
    assert not declared.diagnostics


def test_raised_union_keeps_a_known_gap_and_an_unresolved_member(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
def failure() -> Missing | Unknown: ...

@router.get("/")
def endpoint() -> None:
    raise failure()
""",
    )
    assert codes(report) == ["CAN001", "CAN003"]


@pytest.mark.parametrize(
    ("field", "complete"),
    [
        ("data: dict[str, str]", True),
        ("other: dict[str, str]", False),
        ("data: ClassVar[dict[str, str]]", False),
    ],
)
def test_dataclass_fields_can_implement_protocol_properties(
    tmp_path: Path, field: str, *, complete: bool
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
from dataclasses import dataclass
from typing import ClassVar, Protocol

class Source(Protocol):
    @property
    def data(self) -> dict[str, str]: ...

@dataclass
class Document:
    {field}

@router.get("/")
def endpoint(source: Source) -> dict[str, str]:
    return source.data
""",
        **{
            "unrelated.py": """
from dataclasses import dataclass
if enable_cache:
    limit = 10

@dataclass
class Cache:
    size: int
"""
        },
    )
    assert report.operations[0].complete is complete
    assert codes(report) == ([] if complete else ["CAN003"])


@pytest.mark.parametrize("annotation", ["Exception", "BaseException"])
def test_raised_factory_checks_both_returns_at_the_raise(
    tmp_path: Path, annotation: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
class Conflict(Exception): pass
conflict = Error(error=Conflict, status=409, code="conflict")

def failure(cancelled: bool) -> {annotation}:
    return Conflict() if cancelled else Missing()

@router.get("/wide")
async def wide() -> str:
    raise failure(True)

@router.get("/declared", raises=[missing, conflict])
async def declared() -> str:
    raise failure(True)
""",
    )
    wide, declared = report.operations
    assert wide.complete and declared.complete
    assert codes(report) == ["CAN001", "CAN001"]
    assert {item.message.split(":")[0] for item in wide.diagnostics} == {
        "api.Missing",
        "api.Conflict",
    }
    assert all(item.trace == ("api.wide",) for item in wide.diagnostics)
    assert not declared.diagnostics


@pytest.mark.parametrize("annotation", ["Exception", "BaseException"])
def test_raised_method_follows_assignments_and_respects_handlers(
    tmp_path: Path, annotation: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from service import Service, Conflict

@router.get("/")
async def endpoint(service: Service) -> None:
    try:
        raise await service.failure(True)
    except Conflict:
        pass
""",
        **{
            "service.py": f"""
from api import Missing as NotFound
class Conflict(Exception): pass

class Service:
    async def failure(self, flag: bool) -> {annotation}:
        if flag:
            return Conflict()
        error = NotFound()
        return error
"""
        },
    )
    assert codes(report) == ["CAN001"]
    (finding,) = report.operations[0].diagnostics
    assert "api.Missing" in finding.message
    assert finding.trace == ("api.endpoint",)


@pytest.mark.parametrize("annotation", ["Exception", "BaseException"])
@pytest.mark.parametrize("call", ["failure(error)", "service.failure(error)"])
def test_unresolved_raised_factory_requires_a_precise_return_type(
    tmp_path: Path, annotation: str, call: str
) -> None:
    source = (
        PRELUDE
        + f"""
def failure(error: {annotation}) -> {annotation}:
    return error

class Service:
    def failure(self, error: {annotation}) -> {annotation}:
        return error

@router.get("/", raises=[missing])
def endpoint(service: Service, error: {annotation}) -> None:
    raise {call}
"""
    )
    report = analyze(tmp_path, source)
    assert codes(report) == ["CAN003"]
    assert report.incomplete == 1
    (finding,) = report.operations[0].diagnostics
    assert source.splitlines()[finding.line - 1].strip() == f"raise {call}"
    assert call in finding.message and "precise return type" in finding.message
    assert check_errors_main([str(tmp_path), "--require-complete"]) == 1


@pytest.mark.parametrize("fallback", ["return error", "pass"])
def test_partially_resolved_factory_keeps_the_known_gap(
    tmp_path: Path, fallback: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
def failure(flag: bool, error: Exception) -> Exception:
    if flag:
        return Missing()
    {fallback}

@router.get("/")
def endpoint(error: Exception) -> None:
    raise failure(True, error)
""",
    )
    assert codes(report) == ["CAN001", "CAN003"]


def test_raised_factory_does_not_guess_after_a_nested_assignment(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
def failure(replacement: Exception) -> Exception:
    error = Missing()
    message = str(error := replacement)
    return error

@router.get("/")
def endpoint(error: Exception) -> None:
    raise failure(error)
""",
    )
    assert codes(report) == ["CAN003"]


def test_raised_method_ignores_nested_and_unreachable_returns(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Service:
    @staticmethod
    def failure() -> Exception:
        def inner():
            return Missing()
        return ValueError()
        return Missing()

@router.get("/")
def endpoint() -> None:
    raise Service.failure()
""",
    )
    assert not codes(report)
    assert report.operations[0].complete


@pytest.mark.parametrize(
    "expression", ["Exception()", "BaseException()", "Exception", "BaseException"]
)
def test_direct_builtin_exceptions_stay_complete(
    tmp_path: Path, expression: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
@router.get("/")
def endpoint() -> None:
    raise {expression}
""",
    )
    assert not codes(report)
    assert report.operations[0].complete


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("listed", [False, True])
def test_shared_and_local_contracts(tmp_path: Path, shared: bool, listed: bool) -> None:
    base = PRELUDE if listed else PRELUDE.replace(", raises=[missing]", "")
    prelude = (
        base.replace(
            "router = Router(",
            "router = Router(raises=[missing], ",
        )
        if shared
        else base
    )
    decorator = "@router.get('/')" if shared else "@router.get('/', raises=[missing])"
    report = analyze(
        tmp_path,
        prelude
        + f"""
{decorator}
def endpoint() -> None:
    raise Missing
""",
    )
    assert not codes(report)
    assert report.operations[0].complete


@pytest.mark.parametrize(
    "namespace", ["fastapi_canon", "fastapi_canon.routing.api_router"]
)
def test_api_router_operations_are_checked(tmp_path: Path, namespace: str) -> None:
    report = analyze(
        tmp_path,
        PRELUDE.replace(
            "from fastapi_canon import Router\n",
            f"from {namespace} import Router\n",
        )
        + """
@router.get('/')
def endpoint() -> None:
    raise Missing
""",
    )
    assert codes(report) == ["CAN001"]


def test_unregistered_exception(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Conflict(Exception):
    pass

@router.get('/')
def endpoint() -> None:
    raise Conflict()
""",
    )
    assert codes(report) == ["CAN002"]


def test_import_aliases_reexports_and_dishka_services(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
from fastapi_canon import Router as CanonRouter
from dishka.integrations.fastapi import FromDishka
from app import Service, missing

router = CanonRouter(raises=[missing])

@router.get('/')
async def endpoint(service: FromDishka[Service]) -> None:
    await service.run()
""",
        **{
            "app/__init__.py": "from .services import Service\nfrom .errors import missing",
            "app/errors.py": PRELUDE,
            "app/services.py": """
from .errors import Missing
from .helper import fail as helper

class Service:
    async def run(self) -> None:
        helper()
""",
            "app/helper.py": """
from .errors import Missing

def fail() -> None:
    raise Missing()
""",
        },
    )
    assert len(report.operations) == 1
    assert not codes(report)


def test_constructor_injection_and_abstract_port(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from abc import ABC, abstractmethod

class Repository(ABC):
    @abstractmethod
    async def save(self) -> None: ...

class Service:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    async def run(self) -> None:
        await self._repository.save()
        raise Missing()

@router.post('/')
async def endpoint(service: Service) -> None:
    await service.run()
""",
    )
    assert set(codes(report)) == {"CAN001", "CAN003"}
    assert any(
        item.message.startswith("abstract method without scanned implementation")
        for item in report.operations[0].diagnostics
    )


@pytest.mark.parametrize(
    "handler",
    [
        "except Missing: pass",
        "except Exception: pass",
        "except (ValueError, Missing): pass",
    ],
)
def test_caught_exceptions_do_not_escape(tmp_path: Path, handler: str) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
def helper() -> None:
    raise Missing()

@router.get('/')
def endpoint() -> None:
    try:
        helper()
    {handler}
""",
    )
    assert not codes(report)


def test_exception_translation_and_reraise(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Internal(Exception): pass

def helper() -> None:
    raise Internal()

@router.get('/')
def endpoint() -> None:
    try:
        helper()
    except Internal:
        raise Missing() from None

@router.get('/again')
def again() -> None:
    try:
        helper()
    except Internal:
        raise
""",
    )
    assert codes(report) == ["CAN001", "CAN002"]
    assert "Internal" not in report.operations[0].diagnostics[0].message


def test_mro_uses_most_specific_registered_mapping(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE.replace(
            'feature = Feature(name="api", routers=[router], raises=[missing])', ""
        ).replace("router = Router()", "")
        + """
class Specific(Missing): pass
specific = Error(error=Specific, status=409, code='specific', title='Specific')
router = Router(raises=[missing])
feature = Feature(name="api", routers=[router], raises=[specific])

@router.get('/')
def endpoint() -> None:
    raise Specific()
""",
    )
    assert codes(report) == ["CAN001"]
    assert "api.specific" in report.operations[0].diagnostics[0].message


def test_base_mapping_covers_unregistered_subclass(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Specific(Missing): pass

@router.get('/', raises=[missing])
def endpoint() -> None:
    raise Specific()
""",
    )
    assert not codes(report)


def test_fastapi_dependencies_and_annotated_aliases(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from typing import Annotated
from fastapi import Depends

def authentication() -> str:
    raise Missing()

def nested(identity: Annotated[str, Depends(authentication)]) -> str:
    return identity

Identity = Annotated[str, Depends(nested)]

@router.get('/')
def endpoint(identity: Identity) -> str:
    return identity
""",
    )
    assert codes(report) == ["CAN001"]
    assert report.operations[0].diagnostics[0].trace == ("api.authentication",)


@pytest.mark.parametrize("marker", ["Depends", "Security"])
@pytest.mark.parametrize(
    "parameter",
    [
        "value: Annotated[Session, {marker}(authenticate)]",
        "value: Session = {marker}(authenticate)",
        "value: Annotated[Session, {marker}(Session)]",
        "value: Annotated[Session, {marker}()]",
        "value: Session = {marker}()",
        "value: Annotated[Filters, {marker}()]",
        "value: Annotated[Page, {marker}(Page)]",
        "value: Annotated[None, {marker}(guard)]",
        "value: Annotated[None, {marker}(Guard('admin'))]",
        "value: Annotated[None, {marker}(guard.check)]",
    ],
    ids=[
        "function",
        "default-function",
        "class",
        "annotated-class",
        "default-annotated-class",
        "class-field",
        "class-parameter",
        "instance",
        "constructed-instance",
        "bound-method",
    ],
)
def test_every_dependency_form_is_followed(
    tmp_path: Path, marker: str, parameter: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
from dataclasses import dataclass
from typing import Annotated
from fastapi import Depends, Security

def authenticate() -> None:
    raise Missing()

class Session:
    def __init__(self) -> None:
        raise Missing()

@dataclass
class Filters:
    session: Annotated[None, Depends(authenticate)]

class Page:
    def __init__(self, session: Annotated[Session, Depends()]) -> None:
        self.session = session

class Guard:
    def __init__(self, role: str) -> None:
        self.role = role

    def __call__(self) -> None:
        raise Missing()

    def check(self) -> None:
        raise Missing()

guard = Guard("admin")

@router.get("/")
def endpoint({parameter.format(marker=marker)}) -> None:
    pass
""",
    )

    assert codes(report) == ["CAN001"]


def test_dependencies_built_by_factories_stay_incomplete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from typing import Annotated
from fastapi import Depends

def require(role):
    def check() -> None:
        raise Missing()
    return check

@router.get("/")
def endpoint(value: Annotated[None, Depends(require("admin"))]) -> None:
    pass
""",
    )

    assert codes(report) == ["CAN003"]


@pytest.mark.parametrize("location", ["router", "operation"])
def test_router_and_operation_dependencies(tmp_path: Path, location: str) -> None:
    declarations = (
        "router = Router(dependencies=[Depends(authentication)])"
        if location == "router"
        else ""
    )
    options = (
        ", dependencies=[Depends(authentication)]" if location == "operation" else ""
    )
    report = analyze(
        tmp_path,
        (PRELUDE.replace("router = Router()", "") if location == "router" else PRELUDE)
        + f"""
from fastapi import Depends

def authentication() -> None:
    raise Missing()

{declarations}
@router.get('/'{options})
def endpoint() -> None:
    pass
""",
    )
    assert codes(report) == ["CAN001"]


@pytest.mark.parametrize(
    "body",
    [
        "external()",
        "raise make_exception()",
        "while ready():\n        pass",
        "getattr(router, 'name')()",
    ],
)
def test_incomplete_analysis_is_explicit(tmp_path: Path, body: str) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
@router.get('/')
def endpoint():
    {body}
""",
    )
    assert "CAN003" in codes(report)
    assert report.incomplete == 1


def test_recursion_reaches_a_fixed_point(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
def helper(depth: int):
    if depth:
        helper(depth - 1)
    raise Missing()

@router.get('/')
def endpoint():
    helper(1)
""",
    )
    assert codes(report) == ["CAN001"]
    assert report.operations[0].diagnostics[0].trace == ("api.endpoint", "api.helper")


def test_nested_function_body_is_not_executed(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
@router.get('/')
def endpoint():
    def unused():
        raise Missing()
    return None
""",
    )
    assert not codes(report)


def test_dynamic_contracts_remain_incomplete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
@router.get('/', raises=build_errors())
def endpoint():
    pass
""",
    )
    assert codes(report) == ["CAN003"]


def test_no_application_code_is_imported(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    analyze(
        tmp_path,
        PRELUDE
        + f"""
open({str(marker)!r}, 'w').close()

@router.get('/')
def endpoint():
    pass
""",
    )
    assert not marker.exists()


def test_cli_warning_threshold_and_json_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    analyze(
        tmp_path,
        PRELUDE
        + """
@router.get('/')
def endpoint():
    external()
    raise Missing()
""",
    )
    assert check_errors_main([str(tmp_path)]) == 0
    assert "1 contract gaps; 1 incomplete operations" in capsys.readouterr().out
    assert check_errors_main([str(tmp_path), "--fail-on", "warning"]) == 1
    assert (
        check_errors_main([str(tmp_path), "--require-complete", "--format", "json"])
        == 1
    )
    assert '"complete": false' in capsys.readouterr().out


def test_worker_without_operations_passes_require_complete(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "jobs.py").write_text(
        dedent("""
        from fastapi_canon import Worker

        async def background() -> None: ...

        worker = Worker("jobs", background=[background])
        """),
        encoding="utf-8",
    )

    assert check_errors_main([str(tmp_path), "--require-complete"]) == 0
    assert "declare a Worker" in capsys.readouterr().out


def test_worker_in_a_reference_root_does_not_replace_operations(
    tmp_path: Path,
) -> None:
    (tmp_path / "shared").mkdir()
    (tmp_path / "service").mkdir()
    (tmp_path / "shared" / "jobs.py").write_text(
        'from fastapi_canon import Worker\nworker = Worker("jobs")\n',
        encoding="utf-8",
    )
    arguments = [str(tmp_path / "service"), "--require-complete"]
    references = ["--reference-root", str(tmp_path / "shared")]

    assert check_errors_main([*arguments, *references]) == 1


def test_cli_syntax_error_and_empty_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check_errors_main([str(tmp_path), "--require-complete"]) == 1
    assert "No supported Canon operations" in capsys.readouterr().out
    (tmp_path / "broken.py").write_text("def (", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        check_errors_main([str(tmp_path)])
    assert error.value.code == 2


def test_duplicate_module_roots_rejected(tmp_path: Path) -> None:
    for name in ("one", "two"):
        root = tmp_path / name
        root.mkdir()
        (root / "api.py").write_text("", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="duplicate module"):
        analyze_error_contracts([tmp_path / "one", tmp_path / "two"])


def test_reference_service_detects_removed_contract(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    shutil.copytree(root / "scripts/reference-service/src", tmp_path / "src")
    before = analyze_error_contracts([tmp_path / "src"])
    assert len(before.operations) == 6
    assert before.gaps == 0
    assert before.incomplete == 0
    router = tmp_path / "src/app/features/tasks/presentation/router.py"
    router.write_text(
        router.read_text("utf-8").replace("    raises=[errors.NOT_FOUND],\n", ""),
        encoding="utf-8",
    )
    after = analyze_error_contracts([tmp_path / "src"])
    assert after.incomplete == 0
    assert after.gaps == 1
    finding = next(
        item
        for operation in after.operations
        for item in operation.diagnostics
        if item.code == "CAN002"
    )
    assert "TaskNotFound" in finding.message


def test_handler_translation_from_implicit_failure(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
@router.get('/')
def endpoint(value: str):
    try:
        return int(value)
    except ValueError:
        raise Missing()
""",
    )
    assert "CAN001" in codes(report)


@pytest.mark.parametrize(
    "statement",
    [
        "router = build_router()",
        "router = Router(raises=build_errors())",
        "errors = [missing]; errors.append(build_error()); router = Router(raises=errors)",
    ],
)
def test_dynamic_and_mutated_declarations_are_incomplete(
    tmp_path: Path, statement: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
{statement}
@router.get('/')
def endpoint(): pass
""",
    )
    assert report.incomplete == 1


def test_direct_nested_route_factory_is_complete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
from fastapi_canon import Router
def create_router():
    router = Router()
    @router.get('/')
    def endpoint(): pass
    return router
""",
    )
    assert codes(report) == []
    assert report.incomplete == 0
    assert [operation.function for operation in report.operations] == [
        "api.create_router.<locals>.endpoint"
    ]


def test_unawaited_coroutine_escapes_are_reported(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
async def later():
    raise Missing()

@router.get('/')
def endpoint():
    try:
        return later()
    except Missing:
        return None
""",
    )
    assert codes(report) == ["CAN001"]


def test_shadowed_helper_does_not_use_global_binding(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
def callback(): pass

@router.get('/')
def endpoint(callback):
    callback()
""",
    )
    assert codes(report) == ["CAN003"]


def test_inherited_method_follows_receiver_overrides(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Base:
    def run(self): self.fail()
    def fail(self): pass

class Specific(Base):
    def fail(self): raise Missing()

@router.get('/')
def endpoint(service: Specific):
    service.run()
""",
    )
    assert codes(report) == ["CAN001"]
    assert report.operations[0].diagnostics[0].trace == (
        "api.endpoint",
        "api.Base.run",
        "api.Specific.fail",
    )


def test_constructor_and_property_exceptions(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Value:
    def __init__(self): raise Missing()

class Service:
    @property
    def value(self): raise Missing()

@router.get('/')
def endpoint():
    return Value()

@router.get('/property')
def property_endpoint(service: Service):
    return service.value
""",
    )
    assert codes(report) == ["CAN001", "CAN001"]
    assert report.operations[0].diagnostics[0].trace == (
        "api.endpoint",
        "api.Value.__init__",
    )


def test_lazy_dependency_alias(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from typing import Annotated
from fastapi import Depends
def authentication(): raise Missing()
type Identity = Annotated[str, Depends(authentication)]

@router.get('/')
def endpoint(identity: Identity): pass
""",
    )
    assert codes(report) == ["CAN001"]


def test_cyclic_contract_sequence_is_incomplete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
errors = [*errors]
@router.get('/', raises=errors)
def endpoint(): pass
""",
    )
    assert report.incomplete == 1


def test_recursive_type_alias_is_incomplete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from typing import Annotated
type Service = Annotated[Service, 'metadata']
class Worker:
    def run(self): raise Missing()
@router.get('/')
def endpoint(service: Service): service.run()
""",
    )
    assert report.incomplete == 1


def test_nested_function_defaults_execute(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
def helper(): raise Missing()
@router.get('/')
def endpoint():
    def unused(value=helper()): pass
""",
    )
    assert codes(report) == ["CAN001"]


def test_mutated_contract_does_not_guess_missing_errors(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
shared = []
shared.append(missing)
another_router = Router(raises=shared)
@another_router.get('/')
def endpoint(): raise Missing()
""",
    )
    assert codes(report) == ["CAN003"]


@pytest.mark.parametrize("initially_declared", [False, True])
def test_reassigned_annotated_contract_is_incomplete(
    tmp_path: Path, initially_declared: bool
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
shared: list = {"[missing]" if initially_declared else "[]"}
@router.get('/', raises=shared)
def endpoint(): raise Missing()
shared: list = {"[]" if initially_declared else "[missing]"}
""",
    )
    assert report.gaps == 0
    assert report.incomplete == 1
    assert codes(report) == ["CAN003"]
    assert (
        "reassigned module binding: shared"
        in report.operations[0].diagnostics[0].message
    )
    assert (
        check_errors_main([str(tmp_path), "--fail-on", "warning", "--require-complete"])
        == 1
    )


def test_cli_help_names_the_error_contract_check(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as result:
        check_errors_main(["--help"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "fastapi-canon check errors" in output
    assert "raises declarations" in " ".join(output.split())


@pytest.mark.parametrize("declared", [True, False])
def test_direct_router_contracts(tmp_path: Path, declared: bool) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
secured = Router(raises={"[missing]" if declared else "[]"})
@secured.get('/')
def endpoint(): raise Missing()
""",
    )
    assert codes(report) == ([] if declared else ["CAN001"])


def test_router_dependencies_and_local_raises_combine(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi import Depends
class Conflict(Exception): pass
conflict = Error(error=Conflict, status=409, code='conflict', title='Conflict')
def authentication(): raise Missing()
secured = Router(dependencies=[Depends(authentication)], raises=[conflict])
@secured.get('/')
def endpoint(): raise Conflict()
""",
    )
    assert codes(report) == ["CAN001"]
    assert "api.missing" in report.operations[0].diagnostics[0].message


def test_gate_prerequisites_contribute_errors_and_predicate_calls(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi_canon import authenticated, gate
class Account: pass
class LoginRequired(Exception): pass
login = Error(error=LoginRequired, status=401, code="login_required")
@authenticated(denied=login)
async def signed_in() -> Account:
    raise LoginRequired()
@gate(requires=signed_in)
def admin():
    raise Missing()
@router.get('/', requires=[admin])
def endpoint():
    raise LoginRequired()
""",
    )
    assert codes(report) == ["CAN001"]
    assert "api.missing" in report.operations[0].diagnostics[0].message


def test_authentication_declares_further_failures_for_its_routes(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi_canon import authenticated
class Account: pass
class LoginRequired(Exception): pass
login = Error(error=LoginRequired, status=401, code="login_required")
@authenticated(denied=login, raises=[missing])
async def signed_in() -> Account:
    raise Missing()
secured = Router(requires=signed_in)
@secured.get('/')
def endpoint(): return True
""",
    )
    assert len(report.operations) == 1
    assert codes(report) == []


def test_nested_gates_declare_predicate_failures_for_http_and_websocket(
    tmp_path: Path,
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi_canon import gate
channel = Router(namespace='projects')
@gate(raises=[missing])
def visible():
    raise Missing()
@gate(requires=visible)
def owner():
    return True
@router.get('/', requires=owner)
def endpoint(): return True
@channel.ws.method(requires=owner)
async def view(): return True
""",
    )
    assert len(report.operations) == 2
    assert codes(report) == []


@pytest.mark.parametrize("target", ["router", "operation"])
@pytest.mark.parametrize(("declared", "expected"), [(True, []), (False, ["CAN002"])])
def test_typed_gate_factory_keeps_predicate_and_prerequisite_errors(
    tmp_path: Path, target: str, declared: bool, expected: list[str]
) -> None:
    requirement = "requires=can(Action.DELETE)"
    report = analyze(
        tmp_path,
        f"""
from fastapi_canon import Router
from access import Action, can

router = Router({requirement if target == "router" else ""})

@router.delete("/{{project_id}}", {requirement if target == "operation" else ""})
def endpoint(): return True
""",
        **{
            "access.py": f"""
from enum import Enum
from fastapi_canon import Error, Gate as AccessGate, Inject, gate

class Action(Enum):
    DELETE = "delete"

class Membership:
    permissions: set[Action]

class Missing(Exception): pass
class Revoked(Exception): pass
missing = Error(error=Missing, status=404, code="missing")
revoked = Error(error=Revoked, status=403, code="revoked")

@gate(raises=[missing])
def member(project_id: int) -> Membership:
    raise Missing()

def can(action: Action) -> "AccessGate":
    @gate(requires=member, raises=[{"revoked" if declared else ""}])
    async def check(membership: Inject[Membership]) -> bool:
        if not membership.permissions:
            raise Revoked()
        return action in membership.permissions
    return check

raise RuntimeError("never import")
"""
        },
    )
    assert len(report.operations) == 1
    assert codes(report) == expected
    assert [Path(item.path).name for item in report.operations[0].diagnostics] == [
        "access.py" for _ in expected
    ]


@pytest.mark.parametrize(
    "result", ["check if value else other", "other", "wrap(check)"]
)
def test_ambiguous_gate_factory_stays_incomplete(tmp_path: Path, result: str) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
from fastapi_canon import Gate, gate

def choose(value: bool) -> Gate:
    @gate()
    def check() -> bool:
        return True
    return {result}

@router.get("/", requires=choose(True))
def endpoint(): return True
""",
    )
    assert codes(report) == ["CAN003"]


def test_dynamic_gate_factory_marks_router_incomplete(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
secured = Router(requires=permission("read"))
@secured.get('/')
def endpoint(): return True
""",
    )
    assert codes(report) == ["CAN003"]


@pytest.mark.parametrize(
    "mounting",
    [
        "Application(router_factory=lambda: Router(raises=[missing]))",
        "def make(): return Router(raises=[missing])\n"
        "composition = Application(router_factory=make)",
        "parent = Router(raises=[missing])\nparent.include_router(router)",
        "parent = Router(raises=[missing])\nother = Router()\n"
        "def mount(other): parent.include_router(other)\nmount(router)",
    ],
)
def test_inherited_router_contracts_are_incomplete_instead_of_guessing(
    tmp_path: Path, mounting: str
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
from fastapi_canon import Application
{mounting}
@router.get('/')
def endpoint(): raise Missing()
""",
    )
    assert codes(report) == ["CAN003"]
    form = "router_factory=" if "router_factory=" in mounting else "include_router"
    assert f"through {form} " in report.operations[0].diagnostics[0].message


@pytest.mark.parametrize(
    "raises, expected", [(", raises=[missing]", []), ("", ["CAN001"])]
)
def test_constructor_inherits_only_parent_declarations(
    tmp_path: Path, raises: str, expected: list[str]
) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + f"""
from fastapi_canon import Router
child = Router()
@child.get('/item')
def item(): raise Missing()
children = (child,)
parent = Router(include=children{raises})
""",
    )
    assert codes(report) == expected


def test_plain_router_factory_keeps_contract_analysis(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi_canon import Application
composition = Application(router_factory=lambda: Router(prefix='/api'))
parent = Router(prefix='/v1')
parent.include_router(router)
@router.get('/')
def endpoint(): raise Missing()
""",
    )
    assert codes(report) == ["CAN001"]


@pytest.mark.parametrize(
    "mount",
    [
        "group = Router()\ngroup.include_router(router=child_router)",
        "group = Router(include=routers)",
    ],
)
def test_included_router_contract_is_scoped_to_its_descendants(
    tmp_path: Path, mount: str
) -> None:
    report = analyze(
        tmp_path,
        f"""
from fastapi_canon import Router
from child import Missing, dreaming as child_router, missing, routers

memory = Router(raises=[missing])
{mount}
memory.include_router(group)

trading = Router()
@trading.get('/orders')
def orders():
    raise Missing()
""",
        **{
            "child.py": """
from fastapi_canon import Router, Error
class Missing(Exception): pass
missing = Error(error=Missing, status=404, code="missing")
dreaming = Router()
@dreaming.get('/dreams')
def dreams():
    raise Missing()
routers = [dreaming]
"""
        },
    )
    assert {
        op.function: [item.code for item in op.diagnostics] for op in report.operations
    } == {"api.orders": ["CAN001"], "child.dreams": []}


@pytest.mark.parametrize(
    "mount",
    [
        "session = Router(prefix='/{session_id}', requires=accessible_session)\n"
        "session.include_router(actions)\nsession.include_router(settings)",
        "session = Router(prefix='/{session_id}', requires=accessible_session, "
        "include=[actions, settings])",
    ],
    ids=["include-router", "constructor"],
)
def test_included_operations_inherit_gate_contracts_and_missing_mappings(
    tmp_path: Path, mount: str
) -> None:
    report = analyze(
        tmp_path,
        f"""
import errors
from fastapi_canon import Router, authenticated, gate

class Account: pass
class LookupFailed(Exception): pass

@authenticated(denied=errors.login_required)
async def signed_in() -> Account:
    raise errors.LoginRequired()

@gate(requires=signed_in, raises=[errors.not_found, errors.access_denied])
async def accessible_session(session_id: int) -> bool:
    if session_id == 0:
        raise errors.AccessDenied()
    raise LookupFailed()

actions = Router()
settings = Router()
public = Router()

@actions.post("/star")
async def star(): raise errors.NotFound()

@settings.patch("/title")
async def update(): pass

@public.get("/list")
async def list_sessions(): pass

{mount}
""",
        **{
            "errors.py": """
from fastapi_canon import Error
class LoginRequired(Exception): pass
class NotFound(Exception): pass
class AccessDenied(Exception): pass
login_required = Error(error=LoginRequired, status=401, code="login_required")
not_found = Error(error=NotFound, status=404, code="not_found")
access_denied = Error(error=AccessDenied, status=403, code="access_denied")
"""
        },
    )
    assert {
        op.function: [
            (item.code, item.message.split(":")[0]) for item in op.diagnostics
        ]
        for op in report.operations
    } == {
        "api.star": [("CAN002", "api.LookupFailed")],
        "api.update": [("CAN002", "api.LookupFailed")],
        "api.list_sessions": [],
    }


def test_included_router_checks_dependencies_declared_on_parent(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi import Depends

def authenticate(): raise Missing()

child = Router()
@child.get('/child')
def included(): pass

@router.get('/independent')
def independent(): pass

parent = Router(dependencies=[Depends(authenticate)])
parent.include_router(child)
""",
    )
    assert {
        op.function: [item.code for item in op.diagnostics] for op in report.operations
    } == {"api.included": ["CAN001"], "api.independent": []}


@pytest.mark.parametrize(
    "mount",
    [
        "if enabled: parent.include_router(child)",
        "if enabled: mounted = Router(raises=[missing], include=[child])",
        "parent.include_router(child)\nother.include_router(child)",
    ],
)
def test_uncertain_mount_only_marks_its_child(tmp_path: Path, mount: str) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
child = Router()
@child.get('/child')
def included(): raise Missing()
@router.get('/independent')
def independent(): raise Missing()
""",
        **{
            "assembly.py": f"""
from api import child, missing
from fastapi_canon import Router
parent = Router(raises=[missing])
other = Router()
{mount}
"""
        },
    )
    assert {
        op.function: [item.code for item in op.diagnostics] for op in report.operations
    } == {"api.included": ["CAN003"], "api.independent": ["CAN001"]}
    included = next(op for op in report.operations if op.function == "api.included")
    form = "include=" if "include=" in mount else "include_router"
    assert f"through {form} " in included.diagnostics[0].message


def test_shared_helpers_are_analyzed_once_per_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    analyze(
        tmp_path,
        PRELUDE
        + """
def shared(): raise Missing()
@router.get('/first')
def first(): shared()
@router.get('/second', raises=[missing])
def second(): shared()
""",
    )
    calls: list[str] = []
    original = SourceIndex.environment

    def counted(
        source: SourceIndex,
        function: SourceDefinition,
        receiver: str | None = None,
        dependency_transport: str | None = None,
        *,
        type_arguments: tuple[str, ...] = (),
        exact: bool = False,
    ) -> SymbolEnvironment:
        calls.append(function.name)
        return original(
            source,
            function,
            receiver,
            dependency_transport,
            type_arguments=type_arguments,
            exact=exact,
        )

    monkeypatch.setattr(SourceIndex, "environment", counted)
    report = analyze_error_contracts([tmp_path])
    assert calls.count("api.shared") == 1
    assert codes(report) == ["CAN001"]
    assert not report.operations[1].diagnostics


def test_cached_function_does_not_acquire_route_dependencies(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from fastapi import Depends
def authenticate(): raise Missing()
@router.get('/first', dependencies=[Depends(authenticate)])
def first(): pass
@router.get('/second')
def second(): first()
""",
    )
    assert codes(report) == ["CAN001"]
    assert not report.operations[1].diagnostics


def test_cached_call_graph_preserves_uncertain_modules(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from outer import run
@router.get('/first')
def first(): run()
@router.get('/second')
def second(): run()
""",
        **{
            "outer.py": "from inner import work\ndef run(): work()\n",
            "inner.py": "state = 1\nstate = 2\ndef work(): pass\n",
        },
    )
    assert len(report.operations) == report.incomplete == 2
    assert all(
        "reassigned module binding" in operation.diagnostics[0].message
        for operation in report.operations
    )


def test_cached_inheritance_preserves_uncertain_modules(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
from fastapi_canon import Router
from errors import missing
router = Router(raises=[missing])
@router.get('/first')
def first(): pass
@router.get('/second')
def second(): pass
""",
        **{
            "base.py": "state = 1\nstate = 2\nclass Base(Exception): pass\n",
            "errors.py": """
from fastapi_canon import Error
from base import Base
class Missing(Base): pass
missing = Error(error=Missing, status=404, code='missing', title='Missing')
""",
        },
    )
    assert len(report.operations) == report.incomplete == 2
    assert report.gaps == 0


def test_recursive_summaries_preserve_each_entry_context(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
def a(): b()
def b():
    a()
    raise Missing()
@router.get('/first')
def first(): a()
@router.get('/second')
def second(): b()
""",
    )
    assert report.incomplete == 0
    assert report.gaps == 2
    paths = [
        next(item.trace for item in operation.diagnostics if item.code == "CAN001")
        for operation in report.operations
    ]
    assert paths == [("api.first", "api.a", "api.b"), ("api.second", "api.b")]


def test_summary_retains_first_error_paths_and_order(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
class Conflict(Exception): pass
def shared(flag: bool):
    if flag:
        raise Missing()
    if flag:
        raise Conflict()
    raise Missing()
@router.get('/')
def endpoint(): shared(True)
""",
    )
    assert codes(report) == ["CAN001", "CAN002"]
    first = report.operations[0].diagnostics[0]
    assert (tmp_path / "api.py").read_text("utf-8").splitlines()[
        first.line - 2
    ].strip() == "if flag:"


def test_separate_runs_recheck_changed_helpers(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        PRELUDE
        + """
from helper import work
@router.get('/')
def endpoint(): work()
""",
        **{"helper.py": "def work(): pass\n"},
    )
    assert not codes(report)
    (tmp_path / "helper.py").write_text(
        "from api import Missing\ndef work(): raise Missing()\n", encoding="utf-8"
    )
    assert codes(analyze_error_contracts([tmp_path])) == ["CAN001"]


def test_problem_category_in_declaration_and_catalog(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
from fastapi_canon import Router
from fastapi_canon.error import NotFound as MissingMapping

class RunMissingError(Exception): pass
missing = MissingMapping(RunMissingError)
router = Router()

@router.get("/one", raises=[missing])
def one() -> None:
    raise RunMissingError()

@router.get("/two")
def two() -> None:
    raise RunMissingError()

@router.get("/inline", raises=[MissingMapping(RunMissingError)])
def three() -> None:
    raise RunMissingError()
""",
    )
    assert codes(report) == ["CAN001"]
    assert "api.missing" in report.operations[1].diagnostics[0].message


def test_grouped_categories_cover_each_exception(tmp_path: Path) -> None:
    report = analyze(
        tmp_path,
        """
from fastapi_canon import Router
from fastapi_canon.error import NotFound

class TaskMissing(Exception): pass
class UserMissing(Exception): pass
missing = NotFound(TaskMissing, UserMissing)
router = Router()

@router.get("/one", raises=[missing])
def one(user: bool) -> None:
    if user:
        raise UserMissing()
    raise TaskMissing()

@router.get("/two")
def two() -> None:
    raise UserMissing()
""",
    )
    assert codes(report) == ["CAN001"]
    assert "api.missing" in report.operations[1].diagnostics[0].message


@pytest.mark.parametrize(
    "requires", ['can("read")', 'member & (can("read") | can("write"))']
)
def test_bound_permission_checks_its_own_errors_and_prerequisite(
    tmp_path: Path,
    requires: str,
) -> None:
    report = analyze(
        tmp_path,
        """
from fastapi_canon import Router, gate, permission
from fastapi_canon.error import NotFound

class ProjectMissing(Exception): pass
class RoleMissing(Exception): pass

@gate(raises=[NotFound(ProjectMissing)])
def member(project_id: int) -> bool:
    if project_id < 0: raise ProjectMissing()
    return True

@permission(requires=member)
def can(action: str) -> bool:
    raise RoleMissing()

router = Router()

@router.get("/{project_id}", requires=REQUIREMENTS)
def read() -> None: pass
""".replace("REQUIREMENTS", requires),
    )
    assert codes(report) == ["CAN002"]
    assert "RoleMissing" in report.operations[0].diagnostics[0].message
