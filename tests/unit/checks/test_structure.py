from collections.abc import Iterator
from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks.inventory import Module, ModuleResults
from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.rules import RULES
from fastapi_canon.checks.scan import retain_syntax
from fastapi_canon.checks.source import SourceIndex
from fastapi_canon.checks.structure import Report, analyze_structure

_FEATURE = "from fastapi_canon import Feature\nfeature = Feature(name='jobs')\n"
_ENTRY_POINTS = (
    "router.get('/')",
    "router.sse.get('/')",
    "router.socket('/')",
    "router.ws.method()",
    "router.ws.stream()",
    "router.webrtc('/')",
    "mcp.tool()",
    "mcp.prompt()",
    "mcp.resource('jobs://all')",
    "background.on(Created)",
    "background.consume(source)",
    "background.listener()",
    "background.every(seconds=60)",
    "gate()",
    "authenticated()",
    "permission()",
)
_HANDLERS = """
from fastapi_canon import Router, Inject, Scoped, authenticated, gate, permission
from .jobs import workers as background
from ..application.service import JobService

router = Router()
mcp = router.mcp
"""
_WORKERS = (
    "from fastapi_canon import Background as Group\nworkers = Group(source=source)"
)


def _scan(root: Path, files: dict[str, str], *rules: str) -> Report:
    for name, body in files.items():
        path = root / "app/features/jobs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(body), encoding="utf-8")
    policy = Policy((root,))
    return analyze_structure(policy, policy.enabled(rules or ("ALL",)), root)


@pytest.mark.parametrize("decorator", _ENTRY_POINTS)
def test_injection_checks_cover_canon_entry_points(
    tmp_path: Path, decorator: str
) -> None:
    files = {
        "presentation/jobs.py": _WORKERS,
        "application/service.py": "class JobService: pass",
        "presentation/router.py": _HANDLERS
        + f"""
@{decorator}
async def handle():
    JobService()
""",
    }
    report = _scan(tmp_path, files, "injection", "routing/missing-return-annotation")
    codes = [item.code for item in report.diagnostics]
    assert codes.count("injection/manual-service-construction") == 1
    assert ("routing/missing-return-annotation" in codes) == decorator.startswith(
        ("router.", "mcp.")
    )


@pytest.mark.parametrize("decorator", _ENTRY_POINTS)
def test_dependency_roles_across_entry_points(tmp_path: Path, decorator: str) -> None:
    files = {
        "presentation/jobs.py": _WORKERS,
        "application/service.py": """
            class JobService: pass
            class Validate:
                async def __call__(self, job): ...
        """,
        "domain/ports.py": """
            from typing import Protocol
            class JobRepository(Protocol): pass
        """,
        "presentation/router.py": _HANDLERS
        + f"""
from ..application.service import Validate
from ..domain.ports import JobRepository as Storage
from fastapi_canon import Inject as Get
from typing import Annotated
@{decorator}
async def handle(
    jobs: Get[JobService], /, *,
    validate: "Inject[Scoped[Validate]]",
    store: Annotated[Get[Storage], marker],
): ...
""",
    }
    report = _scan(tmp_path, files, "injection")
    assert [(item.code, item.severity) for item in report.diagnostics] == [
        ("injection/excess-application-services", "warning"),
        ("injection/direct-repository-access", "error"),
    ]
    assert "jobs, validate" in report.diagnostics[0].message
    assert "JobRepository" in report.diagnostics[1].message


def test_direct_repository_construction_and_depends(tmp_path: Path) -> None:
    files = {
        "domain/ports.py": "class JobRepository: pass",
        "presentation/router.py": _HANDLERS
        + """
from fastapi import Depends
from ..domain.ports import JobRepository as Store
@router.get("/")
def get(other=Depends(Store)):
    def deferred():
        return Store()
    return Store().get()
""",
    }
    report = _scan(tmp_path, files, "injection/direct-repository-access")
    assert len(report.diagnostics) == 2
    assert all("Store" in item.message for item in report.diagnostics)


def test_only_distinct_resolved_application_services_count(tmp_path: Path) -> None:
    files = {
        "application/service.py": """
            class JobService: pass
            class CurrentUser:
                def can_read(self): ...
        """,
        "presentation/presenter.py": """
            class Presenter:
                def __call__(self, job): ...
        """,
        "presentation/router.py": _HANDLERS
        + """
from ..application.service import CurrentUser, JobService as Alias
from external import UnknownService, ExternalRepository
from .presenter import Presenter
@router.get("/")
def get(
    jobs: Inject[JobService],
    same: Inject[Scoped[Alias]],
    user: Inject[CurrentUser],
    present: Inject[Presenter],
    other: Inject[UnknownService],
    store: Inject[ExternalRepository],
    plain: JobService,
):
    return present(jobs.get(user))
""",
    }
    assert _scan(tmp_path, files, "injection").diagnostics == ()


def _workflow(tmp_path: Path, decorator: str, body: str) -> Report:
    files = {
        "presentation/jobs.py": _WORKERS,
        "application/service.py": """
            class JobService:
                def get(self, key): ...
                def publish(self, job): ...
            class ValidateReport:
                async def __call__(self, key): ...
            class PublishReport:
                async def __call__(self, key): ...
                async def execute(self, key): ...
        """,
        "presentation/presenter.py": """
            class Present:
                def __call__(self, report): ...
        """,
        "presentation/router.py": _HANDLERS
        + f"""
from ..application.service import ValidateReport, PublishReport
from .presenter import Present
@{decorator}
async def handle(
    key: int,
    validate_report: Inject[ValidateReport],
    publish_report: Inject[PublishReport],
    jobs: Inject[JobService],
    scoped: Inject[Scoped[JobService]],
    present: Inject[Present],
):
    {body}
""",
    }
    return _scan(tmp_path, files, "routing/service-orchestration")


def test_synchronous_callable_results_and_presenters(tmp_path: Path) -> None:
    files = {
        "application/service.py": """
            class Validate:
                def __call__(self, key): ...
            class Publish:
                def __call__(self, key): ...
        """,
        "presentation/router.py": _HANDLERS
        + """
from ..application.service import Validate, Publish
class Present:
    def __call__(self, result): ...

@mcp.tool()
def submit(key: int, validate: Inject[Validate], publish: Inject[Publish]):
    verdict = validate(key)
    if not verdict.valid:
        return verdict
    publish(key)

@router.get("/")
def check(key: int, validate: Inject[Validate], present: Inject[Present]):
    return present(validate(key))
""",
    }
    report = _scan(tmp_path, files, "routing/service-orchestration")
    [finding] = report.diagnostics
    assert "submit calls publish based on the result of validate" in finding.message


@pytest.mark.parametrize("decorator", _ENTRY_POINTS)
def test_conditional_callable_followup(tmp_path: Path, decorator: str) -> None:
    body = (
        "result = await validate_report(key)\n"
        "    if result.valid:\n"
        "        await publish_report(key)"
    )
    report = _workflow(tmp_path, decorator, body)
    [finding] = report.diagnostics
    assert finding.severity == "warning"
    assert "publish_report based on the result of validate_report" in finding.message


@pytest.mark.parametrize(
    ("body", "target"),
    [
        ("jobs.publish(jobs.get(key))", "jobs.publish"),
        ("alias = jobs\n    alias.publish(alias.get(key))", "alias.publish"),
        ("for job in jobs.list():\n        jobs.publish(job)", "jobs.publish"),
        ("job = jobs.get(key)\n    jobs.publish(job)", "jobs.publish"),
        ("if jobs.get(key).valid:\n        jobs.publish(key)", "jobs.publish"),
        (
            "match jobs.get(key).status:\n        case 'ready': jobs.publish(key)",
            "jobs.publish",
        ),
        (
            "match key:\n        case 1 if jobs.get(key).valid: jobs.publish(key)",
            "jobs.publish",
        ),
        (
            "await publish_report.execute(key=await validate_report(key))",
            "publish_report.execute",
        ),
        ("await validate_report(key) and await publish_report(key)", "publish_report"),
        (
            "await publish_report(key) if jobs.get(key).valid else None",
            "publish_report",
        ),
        (
            "async with scoped.open() as service:\n        service.publish(service.get(key))",
            "service.publish",
        ),
    ],
)
def test_dependent_application_calls(tmp_path: Path, body: str, target: str) -> None:
    report = _workflow(tmp_path, "router.post('/')", body)
    [finding] = report.diagnostics
    assert f"calls {target} based on" in finding.message


@pytest.mark.parametrize(
    "body",
    [
        "return present(await validate_report(key))",
        "if jobs.get(key).valid:\n        return present(key)",
        "await validate_report(key)\n    await publish_report(key)",
        "async with scoped.open() as service:\n        yield present(service.get(key))",
        "for item in incoming:\n        yield present(jobs.get(item))",
        "match key:\n        case 1: jobs.get(key)\n        case 2: jobs.publish(key)",
        "result = jobs.get(key)\n    result = key\n    jobs.publish(result)",
        "def deferred():\n        jobs.publish(jobs.get(key))",
        "return lambda: jobs.publish(jobs.get(key))",
        "result = key\n    if key:\n        result = jobs.get(key)\n    else:\n        jobs.publish(result)",
        "result = jobs.get(key)\n    if key:\n        result = key\n    else:\n        result = 0\n    jobs.publish(result)",
    ],
)
def test_transport_and_independent_calls(tmp_path: Path, body: str) -> None:
    assert _workflow(tmp_path, "router.sse.get('/')", body).diagnostics == ()


def test_unrelated_decorators_do_not_create_canon_handlers(tmp_path: Path) -> None:
    files = {
        "presentation/router.py": """
            from external import gate, Background
            background = Background()
            class JobService: pass
            @gate()
            @background.on(Job)
            @background.every(seconds=2)
            def work():
                JobService()
        """,
    }
    assert _scan(tmp_path, files, "injection").diagnostics == ()


def test_all_uses_each_rules_default_severity(tmp_path: Path) -> None:
    policy = Policy((tmp_path,))
    assert policy.enabled() == {}
    assert policy.enabled(["ALL"]) == {
        code: rule.severity for code, rule in RULES.items()
    }


def test_layers_with_only_bytecode_are_ignored(tmp_path: Path) -> None:
    files = {
        "feature.py": _FEATURE,
        "domain/__pycache__/jobs.pyc": "",
        "old/__pycache__/jobs.pyc": "",
        "application/service.py": "",
        "application/services/__pycache__/jobs.pyc": "",
    }
    assert _scan(tmp_path, files, "layout").diagnostics == ()
    report = _scan(tmp_path, {"domain/__init__.py": ""}, "layout")
    assert [item.code for item in report.diagnostics] == ["layout/empty-layer"]


@pytest.mark.parametrize("split", [False, True])
def test_services_can_share_a_module_or_split_by_responsibility(
    tmp_path: Path, split: bool
) -> None:
    files = {"feature.py": _FEATURE}
    if split:
        files["application/services/scheduling.py"] = "class SchedulingService: pass"
        files["application/services/execution.py"] = "class ExecutionService: pass"
        files["application/__init__.py"] = (
            "from .services.scheduling import SchedulingService"
        )
    else:
        files["application/service.py"] = (
            "class SchedulingService: pass\nclass ExecutionService: pass"
        )
        files["application/__init__.py"] = "from .service import SchedulingService"
    files["presentation/router.py"] = "from ..application import SchedulingService"
    report = _scan(tmp_path, files)
    assert report.diagnostics == ()
    assert report.incomplete == ()


@pytest.mark.parametrize("location", ["provider", "providers.responses"])
def test_presentation_wires_presenters_without_infrastructure_imports(
    tmp_path: Path, location: str
) -> None:
    files = {
        "feature.py": f"""
            from fastapi_canon import Feature
            from .infrastructure.provider import Jobs
            from .presentation.{location} import Responses
            feature = Feature(name="jobs", providers=[Jobs, Responses])
        """,
        "infrastructure/provider.py": """
            from dishka import Provider
            class Jobs(Provider): pass
        """,
        "presentation/presenter.py": "class JobPresenter: pass",
        f"presentation/{location.replace('.', '/')}.py": """
            from dishka import Provider, Scope, provide
            from app.features.jobs.presentation.presenter import JobPresenter
            class Responses(Provider):
                presenter = provide(JobPresenter, scope=Scope.REQUEST)
        """,
    }
    assert _scan(tmp_path, files).diagnostics == ()
    files["infrastructure/adapter.py"] = (
        "from ..presentation.presenter import JobPresenter"
    )
    report = _scan(tmp_path, files)
    assert [item.code for item in report.diagnostics] == ["architecture/layer-import"]


@pytest.mark.parametrize(
    ("layer", "single", "plural"),
    [
        ("application", "service", "services"),
        ("infrastructure", "repository", "repositories"),
        ("infrastructure", "provider", "providers"),
        ("presentation", "provider", "providers"),
        ("presentation", "router", "routers"),
        ("presentation", "errors", "errors"),
        ("presentation", "schemas", "schemas"),
        ("presentation", "gates", "gates"),
        ("application", "ports", "ports"),
        ("presentation", "mapper", "mappers"),
        ("infrastructure", "models", "models"),
    ],
)
def test_single_and_split_modules_are_mutually_exclusive(
    tmp_path: Path, layer: str, single: str, plural: str
) -> None:
    report = _scan(
        tmp_path,
        {
            "feature.py": _FEATURE,
            f"{layer}/{single}.py": "",
            f"{layer}/{plural}/__init__.py": "",
            f"{layer}/{plural}/jobs.py": "",
        },
    )
    assert [item.code for item in report.diagnostics] == [
        "layout/module-package-conflict"
    ]


@pytest.mark.parametrize(
    ("path", "source", "rule"),
    [
        ("feature.py", "", "layout/feature-declaration"),
        ("__init__.py", _FEATURE, "layout/feature-location"),
        ("service.py", "", "layout/feature-root"),
        ("handlers/index.py", "", "layout/feature-layers"),
        ("domain/__init__.py", "", "layout/empty-layer"),
        (
            "application/__init__.py",
            "class Service: pass",
            "layout/package-initializer",
        ),
        ("application/utils.py", "", "layout/generic-module"),
        ("application/services/jobs_service.py", "", "naming/module-name"),
        (
            "presentation/jobs.py",
            "from fastapi_canon import Router\nrouter=Router()",
            "layout/router-location",
        ),
        (
            "presentation/jobs.py",
            "from fastapi_canon import Background\nbackground=Background(source=mail)",
            "layout/background-location",
        ),
        (
            "application/di.py",
            "from dishka import Provider as P\nclass Jobs(P): pass",
            "layout/provider-location",
        ),
        (
            "presentation/di.py",
            "from dishka import Provider as P\nclass Responses(P): pass",
            "layout/provider-location",
        ),
        (
            "presentation/requests.py",
            "import pydantic as p\nclass Job(p.BaseModel): pass",
            "layout/schema-location",
        ),
        (
            "domain/data.py",
            "from sqlmodel import SQLModel\nclass Job(SQLModel,table=True): pass",
            "layout/model-location",
        ),
        (
            "presentation/router.py",
            "from fastapi_canon import authenticated as auth\n@auth()\ndef user(): pass",
            "layout/gate-location",
        ),
        (
            "presentation/router.py",
            "class JobsService: pass",
            "layout/service-location",
        ),
        (
            "application/db.py",
            "class JobsRepository: pass",
            "layout/repository-location",
        ),
        (
            "application/service.py",
            "from fastapi_canon.error import NotFound\nmissing=NotFound(Missing)",
            "errors/mapping-location",
        ),
        (
            "domain/entities.py",
            "class Missing(Exception): pass",
            "errors/exception-location",
        ),
    ],
)
def test_feature_roles(tmp_path: Path, path: str, source: str, rule: str) -> None:
    report = _scan(tmp_path, {path: source}, rule)
    assert [item.code for item in report.diagnostics] == [rule]


@pytest.mark.parametrize(
    ("statement", "rule"),
    [
        ("from ..infrastructure import db", "architecture/layer-import"),
        ("from . import adapter", "architecture/layer-import"),
        (
            "from app.features.users.infrastructure import db",
            "architecture/cross-feature-import",
        ),
        (
            "from app.features.jobs.feature import feature",
            "architecture/composition-import",
        ),
        ("from app.main import app", "architecture/composition-import"),
        ("import sqlalchemy.orm as orm", "architecture/framework-import"),
    ],
)
def test_application_imports(tmp_path: Path, statement: str, rule: str) -> None:
    files = {
        "application/service.py": statement,
        "application/__init__.py": "from ..infrastructure import db as adapter",
    }
    report = _scan(tmp_path, files, rule)
    assert any(
        item.path.endswith("/service.py") and item.code == rule
        for item in report.diagnostics
    )


def test_relative_import_cycles_report_a_path(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "application/a.py": "from .b import B",
            "application/b.py": "from .a import A",
        },
        "architecture",
    )
    (issue,) = report.diagnostics
    assert issue.code == "architecture/layer-cycle"
    assert (
        "jobs.application.a" in issue.message and "jobs.application.b" in issue.message
    )


def test_names_resolve_reexports_and_ignore_local_and_unrelated_routers(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "api.py": "from fastapi_canon import Router as R",
            "routes.py": "from .api import R as Routes\njobs: Routes = Routes()",
            "factory.py": "from fastapi_canon import Router\ndef make():\n    other=Router()\n    return other",
            "native.py": "import fastapi as f\nrouter=f.APIRouter()",
            "another.py": "from unrelated import Router\nother=Router()",
            "multi.py": "from fastapi_canon import Router\na=Router()\nb=Router()",
            "consumer.py": "from .routes import jobs as job_router",
        },
        "naming/router-name",
    )
    (issue,) = report.diagnostics
    assert issue.path == "app/features/jobs/routes.py"
    assert issue.line == 2
    assert "'jobs' to 'router'" in issue.message


def test_mcp_operations_use_the_mcp_binding(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": "from fastapi_canon import Router\nrouter = Router()\nmcp = router.mcp",
            "handlers.py": """\
            from .routes import router as jobs
            from other import router, server
            @jobs.mcp.tool()
            def count() -> int: ...
            @jobs.mcp.prompt()
            async def review() -> str: ...
            jobs.mcp.resource("jobs://all")(count)
            tools = jobs.mcp
            @tools.tool()
            def search() -> int: ...
            @router.mcp.tool()
            @server.tool()
            @jobs.ws.method()
            def other() -> int: ...
            from .routes import mcp as imported
            imported.tool()(count)
            """,
        },
        "routing/mcp-binding",
    )
    assert [item.line for item in report.diagnostics] == [3, 5, 7, 9, 16]
    assert "mcp = jobs.mcp" in report.diagnostics[0].message
    assert "Import the MCP routes as mcp" in report.diagnostics[-1].message


def test_handlers_are_registered_with_decorators(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi import APIRouter
            from fastapi_canon import Router
            router = Router()
            mcp = router.mcp
            native = APIRouter()
            @router.get("/jobs")
            @mcp.tool()
            async def jobs() -> int: ...
            router.post("/jobs")(jobs)
            mcp.tool(name="count")(jobs)
            router.ws.method()(jobs)
            router.sse.get(
                "/events",
            )(jobs)
            router.add_api_route("/all", jobs)
            router.add_api_websocket_route("/live", jobs)
            def register(handler) -> None:
                router.delete("/jobs")(handler)
            native.get("/jobs")(jobs)
            native.add_api_route("/all", jobs)
            partial(jobs)(1)
            """,
        },
        "routing/prefer-decorator",
    )
    assert {item.line: item.message for item in report.diagnostics} == {
        9: "Put @router.post(...) above the handler.",
        10: "Put @mcp.tool(...) above the handler.",
        11: "Put @router.ws.method(...) above the handler.",
        12: "Put @router.sse.get(...) above the handler.",
        15: "Put @router.get(path) above the handler.",
        16: "Put @router.websocket(path) above the handler.",
        18: "Put @router.delete(...) above the handler.",
    }


def test_bound_mcp_handlers_keep_router_checks(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """
            from fastapi_canon import Router
            from .gates import allowed
            router = Router(requires=allowed)
            mcp = router.mcp
            @mcp.tool()
            def count() -> int: ...
            """,
            "handlers.py": """
            from .routes import mcp
            from .gates import allowed
            @mcp.prompt(requires=allowed)
            def review(): ...
            """,
        },
        "routing",
        "redundancy",
    )
    assert sorted(item.code for item in report.diagnostics) == [
        "redundancy/gate",
        "routing/missing-return-annotation",
    ]


def test_router_parameters_need_types_across_transports(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi_canon import Router
            from typing import Any as Unknown
            router = Router()
            mcp = router.mcp
            @router.get("/")
            @router.post("/")
            def read(first, /, second: int, *args, limit=1, **options) -> int: ...
            @router.ws.method()
            def cancel(job: Unknown) -> None: ...
            @mcp.tool()
            async def count(filter_by) -> int: ...
            def helper(untyped): ...
            """,
        },
        "routing/missing-parameter-annotation",
    )
    assert [item.line for item in report.diagnostics] == [7, 7, 7, 7, 9, 11]
    assert all(item.severity == "error" for item in report.diagnostics)
    for name in ("first", "args", "limit", "options", "job", "filter_by"):
        assert any(f"'{name}'" in item.message for item in report.diagnostics)


def test_json_returns_require_a_pydantic_model(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi_canon import Router
            from pydantic import BaseModel
            from typing import Any
            router = Router()
            class Job(BaseModel): ...
            class Plain: ...
            @router.get("/", response_model=Job)
            def read() -> dict[str, str]: ...
            @router.post("/")
            async def create() -> Plain: ...
            @router.get("/count")
            def count() -> int: ...
            @router.get("/all")
            def jobs() -> list[Plain]: ...
            @router.get("/find")
            def find() -> Job | None: ...
            @router.api_route("/any", methods=["GET"])
            def anything() -> Any: ...
            @router.get("/unknown")
            def unknown(): ...
            """,
        },
        "routing/pydantic-return-model",
        "routing/missing-return-annotation",
    )
    assert [item.line for item in report.diagnostics] == [8, 10, 12, 14, 16, 18, 20]
    assert report.diagnostics[-1].code == "routing/missing-return-annotation"
    assert all(item.severity == "error" for item in report.diagnostics)


@pytest.mark.parametrize(
    "result",
    [
        "BaseModel",
        "list[BaseModel]",
        "list",
        "list[int]",
        "list[Job | None]",
        "list[Job] | None",
        "list[list[Job]]",
        "list[FileResponse]",
        "Optional[Job]",
        "tuple[Job, ...]",
    ],
)
def test_json_returns_reject_non_model_shapes(tmp_path: Path, result: str) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": f"""
            from typing import Optional
            from fastapi.responses import FileResponse
            from fastapi_canon import Router
            from pydantic import BaseModel
            router = Router()
            class Job(BaseModel): ...
            @router.get("/")
            def read() -> {result}: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    (finding,) = report.diagnostics
    assert "list[Job]" in finding.message


@pytest.mark.parametrize("result", ["None", "'None'", "Nothing"])
def test_empty_json_results_need_a_204_status(tmp_path: Path, result: str) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": f"""
            from fastapi_canon import Router
            router = Router()
            type Nothing = None
            @router.post("/")
            def retry() -> {result}: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    (finding,) = report.diagnostics
    assert "Set status_code=204" in finding.message


@pytest.mark.parametrize(
    ("result", "unresolved"),
    [
        ("Shared", "shared.Job"),
        ("list[Shared]", "shared.Job"),
        ("Local", "shared.Base"),
        ("Starred", "Starred"),
        ("Installed", "mcp.types.Tool"),
    ],
)
def test_unresolved_json_results_ask_for_a_reference_root(
    tmp_path: Path, result: str, unresolved: str
) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": f"""
            from fastapi_canon import Router
            from mcp.types import Tool as Installed
            from shared import *
            from shared import Base, Job as Shared
            router = Router()
            class Local(Base): ...
            @router.get("/")
            def read() -> {result}: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    (finding,) = report.diagnostics
    assert f"Cannot resolve {unresolved} " in finding.message
    assert "reference-roots" in finding.message


def test_response_subclasses_are_exempt_unless_they_send_json(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "responses.py": """
            from fastapi import Response
            from fastapi.responses import JSONResponse, StreamingResponse
            class CsvResponse(Response): ...
            class ExportResponse(CsvResponse): ...
            class ZipResponse(StreamingResponse): ...
            class ProblemResponse(JSONResponse): ...
            """,
            "routes.py": """\
            from fastapi_canon import Router
            from .responses import CsvResponse, ExportResponse, ProblemResponse, ZipResponse
            router = Router()
            text = Router(default_response_class=CsvResponse)
            @router.get("/csv")
            def csv() -> CsvResponse: ...
            @router.get("/export")
            def export() -> ExportResponse: ...
            @router.get("/zip")
            def archive() -> ZipResponse: ...
            @router.get("/class", response_class=CsvResponse)
            def explicit() -> str: ...
            @text.get("/")
            def default() -> str: ...
            @router.get("/problem")
            def problem() -> ProblemResponse: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    assert [item.line for item in report.diagnostics] == [16]


def test_json_returns_follow_imports_aliases_and_model_bases(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "schemas.py": """
            from pydantic import BaseModel as Model, RootModel
            class Schema(Model): ...
            class Job(Schema): ...
            class Jobs(RootModel[list[Job]]): ...
            class Page[T](Model): ...
            type Result = Page[Job]
            type Batch = list[Job]
            """,
            "routes.py": """
            from typing import Annotated, List
            from fastapi_canon import Router
            from .schemas import Job as Item, Jobs, Result, Batch
            router = Router()
            @router.get("/")
            def read() -> "Annotated[Item, 'public']": ...
            @router.get("/all")
            def jobs() -> Jobs: ...
            @router.get("/page")
            def page() -> Result: ...
            @router.get("/items")
            def items() -> list[Item]: ...
            @router.get("/batch")
            def batch() -> Batch: ...
            @router.get("/legacy")
            def legacy() -> List["Item"]: ...
            @router.get("/public")
            def public() -> Annotated[list[Annotated[Item, "item"]], "public"]: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    assert report.diagnostics == ()


def test_non_json_handlers_keep_their_transport_types(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """
            from fastapi import APIRouter, status
            from fastapi.responses import FileResponse, PlainTextResponse
            from fastapi_canon import CanonResponse, Router
            from collections.abc import AsyncIterator
            router = Router()
            native = APIRouter()
            @router.delete("/", response=CanonResponse.empty())
            def remove() -> None: ...
            @router.delete("/all", status_code=status.HTTP_204_NO_CONTENT)
            def clear() -> None: ...
            @router.get("/pdf", response=CanonResponse.binary("application/pdf"))
            def pdf() -> bytes: ...
            @router.get("/download")
            def download() -> FileResponse: ...
            @router.get("/text", response_class=PlainTextResponse)
            def text() -> str: ...
            @router.sse.get("/events")
            async def events() -> AsyncIterator[int]: yield 1
            @router.ws.method()
            def count() -> int: ...
            @native.get("/")
            def other() -> dict: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    assert report.diagnostics == ()


def test_json_contracts_override_a_text_default(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi.responses import JSONResponse, PlainTextResponse
            from fastapi_canon import CanonResponse, Router
            router = Router(default_response_class=PlainTextResponse)
            @router.get("/")
            def read() -> str: ...
            @router.get("/explicit", response_class=JSONResponse)
            def explicit() -> str: ...
            @router.get("/contract", response=CanonResponse.json())
            def contract() -> str: ...
            """,
        },
        "routing/pydantic-return-model",
    )
    assert [item.line for item in report.diagnostics] == [7, 9]


def test_response_class_matches_the_effective_default(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi_canon import Router, CanonResponse
            from fastapi.responses import JSONResponse as JSON, PlainTextResponse
            from starlette.responses import Response
            from fastapi.sse import EventSourceResponse
            router = Router()
            text = Router(default_response_class=PlainTextResponse)
            @router.get("/", response_class=JSON)
            def read() -> int: ...
            @text.get("/", response_class=PlainTextResponse)
            def message() -> str: ...
            @router.delete("/", response=CanonResponse.empty(), response_class=Response)
            def remove() -> None: ...
            @text.post("/", response=CanonResponse.json(), response_class=JSON)
            def update() -> int: ...
            @router.sse.get("/events", response_class=EventSourceResponse)
            def events(): yield 1
            """,
        },
        "redundancy/response-class",
    )
    assert [item.line for item in report.diagnostics] == [7, 9, 11, 13, 15]


def test_response_class_follows_the_contract_media_type(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "contracts.py": """
            from fastapi_canon import CanonResponse as Contract
            pdf = Contract.binary("application/pdf")
            data = Contract(media_type="application/vnd.jobs+json")
            stream = Contract.stream(media_type=content_type)
            """,
            "routes.py": """\
            from fastapi_canon import Router
            from fastapi import Response
            from starlette.responses import JSONResponse, StreamingResponse
            from .contracts import pdf, data, stream
            router = Router()
            @router.get("/pdf", response=pdf, response_class=Response)
            @router.get("/data", response=data, response_class=JSONResponse)
            @router.get("/file", response=pdf, response_class=StreamingResponse)
            @router.get("/stream", response=stream, response_class=Response)
            def read() -> Response: ...
            """,
        },
        "redundancy/response-class",
    )
    assert [item.line for item in report.diagnostics] == [6, 7]


def test_response_class_overrides_and_unknown_defaults_are_preserved(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """
            from fastapi_canon import Router, CanonResponse
            from fastapi.responses import JSONResponse, PlainTextResponse
            from custom import CustomEvents
            router = Router()
            text = Router(default_response_class=PlainTextResponse)
            other = Router(**options)
            child = Router()
            text.include_router(child)
            @router.get("/", response_class=PlainTextResponse)
            @text.get("/", response_class=JSONResponse)
            @child.get("/", response_class=JSONResponse)
            @other.get("/", response_class=JSONResponse)
            @router.get("/custom", response=custom, response_class=JSONResponse)
            @router.get("/empty", response=CanonResponse.empty(), response_class=JSONResponse)
            @router.get("/options", response_class=JSONResponse, **options)
            def read() -> str: ...
            @router.sse.post("/events", response_class=CustomEvents)
            @router.get("/stream", response_class=JSONResponse)
            def events(): yield 1
            """,
        },
        "redundancy/response-class",
    )
    assert report.diagnostics == ()


def test_operation_id_follows_name_and_namespace_but_not_summary(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi_canon import Router
            router = Router()
            jobs = Router(namespace="jobs")
            custom = Router(namespace="jobs", generate_unique_id_function=make_id)
            dynamic = Router(namespace=namespace)
            @router.get("/", operation_id="read")
            @router.get("/all", name="list", operation_id="list")
            @jobs.get("/", name="list", operation_id="jobs.list")
            @jobs.get("/other", operation_id="read", summary="read")
            @router.get("/title", operation_id="title", summary="title")
            @jobs.get("/named", name=public_name, operation_id="jobs.read")
            @custom.get("/", operation_id="jobs.read")
            @dynamic.get("/", operation_id="read")
            @router.get("/id", operation_id="read", generate_unique_id_function=make_id)
            def read() -> int: ...
            """,
        },
        "redundancy/operation-id",
    )
    assert [item.line for item in report.diagnostics] == [6, 7, 8]


def test_operation_id_follows_the_namespaces_of_including_routers(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi import FastAPI
            from fastapi_canon import Router
            members = Router(namespace="members")
            settings = Router()
            guests = Router(namespace="guests")
            projects = Router(namespace="projects", include=[members, settings])
            api = Router(namespace="v1", include=[projects])
            dynamic = Router(namespace=namespace, include=[guests])
            FastAPI().include_router(api)
            @members.get("/a", operation_id="v1.projects.members.read")
            @members.get("/b", operation_id="members.read")
            @settings.get("/c", operation_id="v1.projects.read")
            @api.get("/d", operation_id="v1.read")
            @guests.get("/e", operation_id="guests.read")
            def read() -> int: ...
            """,
        },
        "redundancy/operation-id",
    )
    assert [item.line for item in report.diagnostics] == [10, 12, 13]


def test_operation_id_is_kept_while_a_named_router_includes_unknown_routers(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """\
            from fastapi_canon import Router
            jobs = Router(namespace="jobs")
            parent = Router(namespace="admin", include=children())
            @jobs.get("/", operation_id="jobs.read")
            def read() -> int: ...
            """,
        },
        "redundancy/operation-id",
    )
    assert report.diagnostics == ()


def test_canon_handlers_distinguish_derived_and_explicit_contracts(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/router.py": """
        from fastapi import Depends, Response
        from fastapi_canon import Router as R
        from pydantic import BaseModel
        from .gates import allowed
        from .errors import missing

        class Job(BaseModel): pass
        class JobService: pass
        router = R(namespace="jobs", requires=allowed, raises=[missing])

        @router.get("/", requires=allowed, raises=[missing], status_code=200,
                    operation_id="jobs.get", response_model=Job)
        def get(jobs: JobService = Depends(JobService)) -> Job:
            return JobService().get()

        @router.delete("/")
        def remove():
            return Response(status_code=204)

        @router.get("/other", response_model=Job, operation_id="stable", status_code=201)
        def other() -> dict:
            return {}

        @router.delete("/cookies")
        def cookies() -> Response:
            return Response(status_code=204, headers={"x-name":"value"})
    """
        },
        "routing",
        "injection",
        "redundancy",
    )
    assert sorted(item.code for item in report.diagnostics) == [
        "injection/manual-service-construction",
        "injection/prefer-inject",
        "redundancy/error",
        "redundancy/gate",
        "redundancy/operation-id",
        "redundancy/response-model",
        "redundancy/status-code",
        "routing/contract-in-router",
        "routing/missing-return-annotation",
        "routing/prefer-empty-response",
        "routing/pydantic-return-model",
    ]


def test_registrations_follow_router_aliases_and_expanded_lists(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/routers/read.py": "from fastapi_canon import Router\nrouter = Router()",
            "presentation/routers/all.py": "from fastapi_canon import Router\nfrom .read import router as read\nrouter = Router(include=[read])",
            "feature.py": """
            from fastapi_canon import Feature
            from .presentation.routers.all import router
            routes = (router,)
            feature = Feature(name="jobs",routers=[*routes])
        """,
        },
    )
    assert report.diagnostics == ()
    assert report.incomplete == ()


def test_only_tables_in_feature_integrations_register_models(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "infrastructure/models.py": """
                from fastapi_canon.integrations.database import Tables as Schema
                from sqlmodel import SQLModel

                class Job(SQLModel, table=True): pass
                class Run(SQLModel, table=True): pass
                class Other(SQLModel, table=True): pass

                more = (Run,)
                schema = Schema(Job, *more)
                unused = Schema(Other)
            """,
            "feature.py": """
                from fastapi_canon import Feature
                from fastapi_canon.integrations.opentelemetry import Instrumentation
                from .infrastructure.models import Other, schema

                parts = (schema, Instrumentation(Other))
                feature = Feature(name="jobs", integrations=[*parts])
            """,
        },
        "composition/unregistered-table",
    )
    assert report.incomplete == ()
    (missing,) = report.diagnostics
    assert "Other" in missing.message


def test_dynamic_tables_mark_registration_incomplete(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "feature.py": """
                from fastapi_canon import Feature
                from fastapi_canon.integrations.database import Tables
                from sqlmodel import SQLModel

                class Job(SQLModel, table=True): pass
                feature = Feature(name="jobs", integrations=[Tables(*discover())])
            """,
        },
        "composition/unregistered-table",
    )
    assert report.diagnostics == ()
    (unknown,) = report.incomplete
    assert "integrations=" in unknown.message


def test_reports_unregistered_declarations(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "feature.py": """
        from fastapi_canon import Application, Feature, Router, Background
        from dishka import Provider
        from sqlmodel import SQLModel
        app=Application(features=[])
        feature=Feature(name='jobs')
        router=Router()
        background=Background(source=queue)
        class Jobs(Provider): pass
        class Job(SQLModel, table=True): pass
    """
        },
        "composition",
    )
    assert {item.code for item in report.diagnostics} == {
        "composition/unregistered-router",
        "composition/unregistered-feature",
        "composition/unregistered-background",
        "composition/unregistered-provider",
        "composition/unregistered-table",
    }


def test_worker_registers_only_its_listed_probe_routers(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/ready.py": "from fastapi_canon import Router\nrouter = Router()",
            "presentation/live.py": "from fastapi_canon import Router\nrouter = Router()",
            "../../worker.py": """
                from fastapi_canon import Worker as Runner
                from app.features.jobs.presentation.ready import router as ready

                worker = Runner("jobs", routers=[ready])
            """,
        },
        "composition/unregistered-router",
    )
    assert report.incomplete == ()
    (missing,) = report.diagnostics
    assert missing.path == "app/features/jobs/presentation/live.py"


def test_dynamic_worker_probes_are_incomplete(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/router.py": "from fastapi_canon import Router\nrouter = Router()",
            "../../worker.py": """
                from fastapi_canon import Worker

                worker = Worker("jobs", routers=discover())
            """,
        },
        "composition/unregistered-router",
    )
    assert report.diagnostics == ()
    (unknown,) = report.incomplete
    assert unknown.path == "app/worker.py"
    assert "routers=" in unknown.message


def test_application_options_cannot_register_a_probe_router(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/router.py": "from fastapi_canon import Router\nrouter = Router()",
            "../../app.py": """
                from fastapi_canon import Application

                app = Application(**options)
            """,
        },
        "composition/unregistered-router",
    )
    assert report.incomplete == ()
    (missing,) = report.diagnostics
    assert missing.path == "app/features/jobs/presentation/router.py"


def test_dynamic_registration_is_local_to_one_feature_and_selected_rule(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "feature.py": "from fastapi_canon import Feature\nfeature=Feature(name='jobs',routers=discover(),providers=more())",
            "presentation/router.py": "from fastapi_canon import Router\nrouter=Router()",
            "../users/presentation/router.py": "from fastapi_canon import Router\nrouter=Router()",
        },
        "composition/unregistered-router",
    )
    (missing,) = report.diagnostics
    assert missing.path == "app/features/users/presentation/router.py"
    (unknown,) = report.incomplete
    assert "routers=" in unknown.message


def test_gate_and_error_advice_is_specific_to_canon(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/router.py": """
        from fastapi import Depends, HTTPException
        from fastapi_canon import Router, gate

        @gate()
        def signed_in() -> bool:
            return True

        router = Router(namespace="jobs", dependencies=[Depends(signed_in)])

        @router.get("/")
        def list_jobs() -> None:
            raise HTTPException(403)

        @router.get("/native", http_statuses=[404], operation_id="jobs.find")
        def find_jobs() -> None:
            raise HTTPException(404)
    """
        },
        "routing/prefer-requires",
        "errors/prefer-error-declaration",
        "naming/handler-name",
    )
    assert {issue.code for issue in report.diagnostics} == {
        "routing/prefer-requires",
        "errors/prefer-error-declaration",
        "naming/handler-name",
    }


def test_fastapi_responses_do_not_declare_canon_errors(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/router.py": """\
            from fastapi import HTTPException
            from fastapi_canon import Router

            router = Router()

            @router.get("/raw", responses={409: {"description": "Busy"}})
            def raw() -> None:
                raise HTTPException(409, "busy")

            @router.get("/normalized", http_statuses=[409])
            def normalized() -> None:
                raise HTTPException(409, "busy")
            """
        },
        "errors/prefer-error-declaration",
    )
    (issue,) = report.diagnostics
    assert issue.line == 8
    assert "http_statuses=" in issue.message
    assert "responses=" in issue.message


def test_presentation_mappings_are_imported_through_errors(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/errors.py": """\
            from fastapi_canon.error import NotFound
            NOT_FOUND = NotFound(JobMissing)
            DETAIL = "No job"
            """,
            "presentation/router.py": """\
            from .errors import DETAIL
            from .errors import NOT_FOUND as NOT_FOUND_ERROR
            from ..application.errors import JobMissing
            from other.errors import NOT_FOUND
            """,
            "presentation/gates.py": "from app.features.jobs.presentation.errors import NOT_FOUND",
        },
        "errors/mapping-namespace",
    )
    gate, router = report.diagnostics
    assert gate.path.endswith("/gates.py")
    assert gate.severity == "warning"
    assert "from app.features.jobs.presentation import errors" in gate.message
    assert router.path.endswith("/router.py")
    assert router.line == 2
    assert "from . import errors" in router.message
    assert "errors.NOT_FOUND" in router.message
    assert "NOT_FOUND_ERROR" in router.message


def test_mapping_namespace_drops_the_repeated_error_suffix(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/errors.py": """\
            from fastapi_canon import Error
            NOT_FOUND_ERROR = Error(error=JobMissing, status=404, code="job_missing")
            OTHER_ERROR = 500
            """,
            "presentation/router.py": "from . import errors\nraises = [errors.NOT_FOUND_ERROR]",
        },
        "errors",
    )
    issue, preset = report.diagnostics
    assert preset.code == "errors/prefer-error-preset"
    assert "NotFound" in preset.message
    assert issue.code == "errors/mapping-namespace"
    assert issue.path.endswith("/errors.py")
    assert issue.line == 2
    assert "Rename NOT_FOUND_ERROR to NOT_FOUND" in issue.message
    assert "use errors.NOT_FOUND." in issue.message


def test_split_error_package_can_reexport_mappings(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/errors/read.py": """
            from fastapi_canon.error import NotFound
            MISSING = NotFound(JobMissing)
            """,
            "presentation/errors/__init__.py": "from .read import MISSING as NOT_FOUND",
            "presentation/routers/read.py": "from .. import errors\nraises = [errors.NOT_FOUND]",
            "presentation/routers/write.py": "from ..errors import NOT_FOUND",
        },
        "errors",
    )
    (issue,) = report.diagnostics
    assert issue.code == "errors/mapping-namespace"
    assert issue.path.endswith("/write.py")
    assert "from .. import errors" in issue.message
    assert "errors.NOT_FOUND" in issue.message


@pytest.mark.parametrize(
    ("status", "preset"),
    [
        (401, "Unauthenticated"),
        (403, "Forbidden"),
        (404, "NotFound"),
        (409, "Conflict"),
        (422, "InvalidArgument"),
        (429, "RateLimited"),
        (503, "Unavailable"),
    ],
)
def test_error_preset_matches_the_status(
    tmp_path: Path, status: int, preset: str
) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/errors.py": f"""\
            from fastapi_canon import Error as Mapping
            from fastapi_canon.error import {preset}
            mapped = Mapping(
                error=JobFailed, status={status}, code="public_code",
                title="Job failed", detail=describe, headers=headers,
                extensions=fields, extensions_model=Fields,
            )
            preferred = {preset}(JobFailed, code="public_code")
            """,
        },
        "errors/prefer-error-preset",
    )
    (issue,) = report.diagnostics
    assert issue.line == 3
    assert issue.severity == "note"
    assert f"fastapi_canon.error.{preset}" in issue.message
    assert "code=" in issue.message


def test_inline_errors_resolve_imported_statuses_and_constructors(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "public.py": "from fastapi_canon import Error as Problem\nMISSING = 404",
            "presentation/router.py": """\
            from http import HTTPStatus
            from fastapi import status as codes
            from starlette.status import HTTP_409_CONFLICT as duplicate
            from ..public import Problem, MISSING
            import fastapi_canon as canon
            router = canon.Router(raises=[
                Problem(error=Missing, status=MISSING, code="missing"),
                canon.Error(error=Busy, status=duplicate, code="busy"),
            ])
            @router.get("/", raises=[
                Problem(error=Gone, status=codes.HTTP_404_NOT_FOUND, code="gone"),
                Problem[Taken](error=Taken, status=HTTPStatus.CONFLICT, code="taken", data=Ref),
                Problem(error=Bad, status=codes.HTTP_422_UNPROCESSABLE_CONTENT, code="bad"),
                Problem(error=Lost, status=HTTPStatus.NOT_FOUND.value, code="lost"),
            ])
            def get() -> None: ...
            """,
        },
        "errors",
    )
    assert [issue.line for issue in report.diagnostics] == [7, 8, 11, 12, 13, 14]
    assert all(
        issue.code == "errors/prefer-error-preset" for issue in report.diagnostics
    )


def test_error_preset_requires_a_known_equivalent(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/errors.py": """\
            from fastapi_canon import Error
            from other import Error as Other, status
            a = Error(error=Missing, status=410, code="gone")
            b = Error(error=Missing, status=lookup(), code="missing")
            c = Error(error=Missing, status=status.HTTP_404_NOT_FOUND, code="missing")
            d = Error(error=Missing, status=404, code="missing", **options)
            e = Error(error=Missing, status=404, code="missing", type=uri)
            f = Error(error=Missing, status=404, code="missing", openapi_headers=headers)
            g = Error(error=Missing, status=404, code="missing", description=text)
            h = Error(error=Missing, status=404, code="missing", example=example)
            i = Error(error=Missing, status=404, code="missing", schema_name="Missing")
            j = Other(error=Missing, status=404, code="missing")
            """,
        },
        "errors/prefer-error-preset",
    )
    assert report.diagnostics == ()


def test_error_references_follow_import_aliases(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/errors.py": """
            from fastapi_canon.error import NotFound
            missing = NotFound(JobMissing)
            obsolete = NotFound(OldJobMissing)
        """,
            "presentation/router.py": """
            from .errors import missing as job_missing
            from fastapi_canon import Router
            router = Router(raises=[job_missing])
        """,
        },
        "errors/unused-error",
    )
    (issue,) = report.diagnostics
    assert "obsolete" in issue.message


def test_retained_syntax_rechecks_reexports_and_removed_registrations(
    tmp_path: Path,
) -> None:
    files = {
        "presentation/router.py": "from .api import R\nrouter = R()",
        "presentation/api.py": "from fastapi_canon import Router as R",
        "feature.py": (
            "from fastapi_canon import Feature\n"
            "from .presentation.router import router\n"
            "feature = Feature(name='jobs', routers=[router])"
        ),
    }
    rule = "composition/unregistered-router"
    with retain_syntax():
        assert _scan(tmp_path, files, rule).diagnostics == ()
        (tmp_path / "app/features/jobs/feature.py").unlink()
        (finding,) = _scan(tmp_path, {}, rule).diagnostics
        assert finding.code == rule
        assert finding.path.endswith("presentation/router.py")
        replaced = {"presentation/api.py": "from other_library import Router as R"}
        assert _scan(tmp_path, replaced, rule).diagnostics == ()


def test_module_results_are_reused_until_a_module_they_read_changes(
    tmp_path: Path,
) -> None:
    computed: list[str] = []

    def exported(module: Module) -> Iterator[str]:
        computed.append(module.name)
        for node in module.source.syntax(module.name).facts.loads:
            yield module.resolve(node)

    def run(**files: str) -> dict[str, tuple[str, ...]]:
        computed.clear()
        for name, body in files.items():
            (tmp_path / f"{name}.py").write_text(body, encoding="utf-8")
        source = SourceIndex.for_structure((tmp_path,))
        return {
            name: Module(name, source, Policy((tmp_path,)), results).reuse(exported)
            for name in source.paths
        }

    results = ModuleResults()
    with retain_syntax():
        names = run(
            models="from base import Row", api="from models import Row\nRow", other="1"
        )
        assert names["api"] == ("base.Row",)
        assert computed == ["api", "models", "other"]
        assert run(other="2") == names
        assert computed == ["other"]
        assert run(models="class Row: pass")["api"] == ("models.Row",)
        assert computed == ["api", "models"]


def test_retained_results_follow_the_configuration(tmp_path: Path) -> None:
    files = {"feature.py": _FEATURE}
    with retain_syntax():
        assert _scan(tmp_path, files, "naming").diagnostics == ()
        policy = Policy((tmp_path,), names={"naming/feature-name": "jobs"})
        levels = policy.enabled(("naming",))
        (finding,) = analyze_structure(policy, levels, tmp_path).diagnostics
        assert finding.code == "naming/feature-name"
        assert _scan(tmp_path, files, "naming").diagnostics == ()


def test_retained_results_follow_mounts_in_other_modules(tmp_path: Path) -> None:
    files = {
        "presentation/router.py": """
            from fastapi.responses import JSONResponse
            from fastapi_canon import Router
            router = Router()
            @router.get("/", response_class=JSONResponse)
            def list_jobs() -> dict[str, str]: return {}
        """,
        "presentation/parent.py": """
            from fastapi_canon import Router
            from .router import router
            parent = Router()
        """,
    }
    rule = "redundancy/response-class"
    with retain_syntax():
        (finding,) = _scan(tmp_path, files, rule).diagnostics
        assert finding.code == rule
        mounted = files["presentation/parent.py"].replace(
            "Router()", "Router(include=[router])"
        )
        report = _scan(tmp_path, {"presentation/parent.py": mounted}, rule)
        assert report.diagnostics == ()


def test_router_ancestors_respect_direct_and_nested_mounts(tmp_path: Path) -> None:
    files = {
        "presentation/router.py": """
            from fastapi_canon import Router
            from .gates import allowed
            router = Router()
            @router.get("/", requires=allowed)
            def list_jobs() -> None: pass
        """,
        "presentation/parent.py": """
            from fastapi_canon import Router
            from .router import router
            from .gates import allowed
            parent = Router(requires=allowed)
            parent.include_router(router)
        """,
    }
    with retain_syntax():
        report = _scan(tmp_path, files, "redundancy/gate")
        assert [issue.code for issue in report.diagnostics] == ["redundancy/gate"]
        nested = files["presentation/parent.py"].replace(
            "parent.include_router(router)",
            "def mount(): parent.include_router(router)",
        )
        report = _scan(tmp_path, {"presentation/parent.py": nested}, "redundancy/gate")
        assert report.diagnostics == ()


def test_incomplete_feature_list_identifies_the_factory(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text(
        "from fastapi_canon import Application\n"
        "from app.features.jobs.feature import feature as jobs\n"
        "from shared import platform\n"
        "app = Application(features=[jobs, platform('key')])",
        encoding="utf-8",
    )
    report = _scan(tmp_path, {"feature.py": _FEATURE}, "composition")
    assert report.diagnostics == ()
    (finding,) = report.incomplete
    assert "features=" in finding.message
    assert "platform(...)" in finding.message
    assert "module-level Feature" in finding.message
    assert "key" not in finding.message


def test_dynamic_application_without_feature_modules_is_still_incomplete(
    tmp_path: Path,
) -> None:
    (tmp_path / "main.py").write_text(
        "from fastapi_canon import Application as App\napp = App(**settings)",
        encoding="utf-8",
    )
    report = _scan(tmp_path, {}, "composition/unregistered-feature")
    (finding,) = report.incomplete
    assert finding.path == "main.py"
    assert "features=" in finding.message


def test_split_router_and_provider_advice(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "presentation/router.py": """
        from fastapi import APIRouter
        from fastapi_canon import Background, Router
        from dishka import Provider, provide
        native = APIRouter()
        jobs = Router(include=[native])
        job_background = Background(source=work)
        class Repo: pass
        class Jobs:
            def __init__(self, repo: Repo) -> None: pass
        class JobProvider(Provider):
            @provide
            def jobs(self, repo: Repo) -> Jobs:
                return Jobs(repo)
    """
        },
        "routing",
        "injection",
        "naming",
        "layout/multiple-routers",
    )
    assert {item.code for item in report.diagnostics} == {
        "routing/prefer-canon-router",
        "layout/multiple-routers",
        "naming/background-name",
        "injection/prefer-static-provider",
    }


@pytest.mark.parametrize(
    ("statement", "base"),
    [
        ("from pydantic_settings import BaseSettings", "BaseSettings"),
        ("from pydantic_settings import BaseSettings as Env", "Env"),
        ("import pydantic_settings as ps", "Mixin, ps.BaseSettings"),
        ("from pydantic_settings.main import BaseSettings", "BaseSettings"),
    ],
)
def test_settings_warns_only_on_direct_pydantic_bases(
    tmp_path: Path, statement: str, base: str
) -> None:
    report = _scan(
        tmp_path,
        {
            "infrastructure/settings.py": f"""
            {statement}

            class Mixin: pass
            class Common({base}): pass
            class Child(Common): pass
            """
        },
        "settings",
    )
    (finding,) = report.diagnostics
    assert finding.line == 5
    assert finding.code == "settings/prefer-canon-settings"
    assert finding.severity == "warning"
    assert "fastapi_canon.integrations.settings.Settings" in finding.message


def test_settings_accepts_canon_and_third_party_bases(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "infrastructure/settings.py": """
            from fastapi_canon.integrations.settings import Settings
            from pydantic_settings import SettingsConfigDict
            from vendor import BaseSettings

            class Database(Settings):
                model_config = SettingsConfigDict(env_prefix="DATABASE_")

            class Client(BaseSettings): pass
            """
        },
        "settings/prefer-canon-settings",
    )
    assert report.diagnostics == ()


def test_static_provider_requires_a_known_constructor_without_hidden_options(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "infrastructure/provider.py": """
            from pathlib import Path
            from dishka import Provider, provide
            from pydantic_settings import BaseSettings
            from external import Client

            class Store:
                def __init__(self, path: Path | None = None) -> None: pass

            class Settings(BaseSettings): pass

            class JobProvider(Provider):
                @provide
                def store(self) -> Store:
                    return Store()

                @provide
                def settings(self) -> Settings:
                    return Settings()

                @provide
                def client(self) -> Client:
                    return Client()
            """
        },
        "injection/prefer-static-provider",
    )
    assert report.diagnostics == ()


@pytest.mark.parametrize(
    "parameters",
    [
        "repo: Repo, *, limit: int = 10",
        "repo: Repo, *args: int",
        "repo: Repo, **kwargs: int",
        "repo: Repo | None",
        "repo",
    ],
)
def test_static_provider_requires_matching_constructor_dependencies(
    tmp_path: Path, parameters: str
) -> None:
    report = _scan(
        tmp_path,
        {
            "infrastructure/provider.py": f"""
            from dishka import Provider, provide

            class Repo: pass
            class Jobs:
                def __init__(self, {parameters}) -> None: pass

            class JobProvider(Provider):
                @provide
                def jobs(self, repo: Repo) -> Jobs:
                    return Jobs(repo)
            """
        },
        "injection/prefer-static-provider",
    )
    assert report.diagnostics == ()


def test_static_provider_follows_imported_constructor_and_dependency_aliases(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "application/service.py": """
            class Repo: pass
            class Service:
                def __init__(self, repository: Repo, limit: int = 10) -> None: pass

            class Jobs(Service): pass
            """,
            "infrastructure/provider.py": """
            from dishka import Provider, provide
            from ..application.service import Jobs, Repo as Repository

            class JobProvider(Provider):
                @provide
                def jobs(self, repo: Repository, limit: int) -> Jobs:
                    return Jobs(repo, limit)

                @provide
                def limited(self, repo: Repository) -> Jobs:
                    return Jobs(repo)
            """,
        },
        "injection/prefer-static-provider",
    )
    (finding,) = report.diagnostics
    assert finding.code == "injection/prefer-static-provider"
    assert finding.message == "Replace the method with jobs = provide(Jobs)."


_FORWARDED = {
    "domain/ports.py": """
        class Session: pass
        class Jobs: pass
    """,
    "infrastructure/repository.py": """
        from ..domain.ports import Jobs, Session

        class SqlJobs(Jobs):
            def __init__(self, sessions: list[Session], *, limit: int) -> None: pass
    """,
}


@pytest.mark.parametrize(
    ("decorator", "call", "registration"),
    [
        (
            "@provide",
            "SqlJobs(sessions, limit=limit)",
            "provide(SqlJobs, provides=Jobs)",
        ),
        (
            "@provide(scope=Scope.APP, cache=False)",
            "SqlJobs(limit=limit, sessions=sessions)",
            "provide(SqlJobs, scope=Scope.APP, cache=False, provides=Jobs)",
        ),
        (
            "@provide(provides=Jobs)",
            "repository.SqlJobs(sessions, limit=limit)",
            "provide(repository.SqlJobs, provides=Jobs)",
        ),
    ],
)
def test_static_provider_suggests_the_registration(
    tmp_path: Path, decorator: str, call: str, registration: str
) -> None:
    report = _scan(
        tmp_path,
        _FORWARDED
        | {
            "infrastructure/provider.py": f"""
            from dishka import Provider, Scope, provide
            from . import repository
            from .repository import SqlJobs
            from ..domain.ports import Jobs, Session as Db

            class JobProvider(Provider):
                {decorator}
                def jobs(self, sessions: list[Db], limit: int) -> Jobs:
                    return {call}
            """
        },
        "injection/prefer-static-provider",
    )
    (finding,) = report.diagnostics
    assert finding.message == f"Replace the method with jobs = {registration}."


@pytest.mark.parametrize(
    ("signature", "statement"),
    [
        ("sessions: list[int], limit: int", "return SqlJobs(sessions, limit=limit)"),
        ("sessions: list[Session]", "return SqlJobs(sessions, limit=10)"),
        (
            "sessions: list[Session], limit: int",
            "return SqlJobs(sessions, limit=limit + 1)",
        ),
        (
            "sessions: list[Session], limit: int = 5",
            "return SqlJobs(sessions, limit=limit)",
        ),
        (
            "sessions: list[Session], limit: int, seed: int",
            "return SqlJobs(sessions, limit=limit)",
        ),
        (
            "sessions: list[Session], limit: int",
            "yield SqlJobs(sessions, limit=limit)",
        ),
        ("limit: int", "return Cached(limit)"),
        ("limit: int", "return Wrapped(limit)"),
    ],
)
def test_static_provider_keeps_factories_that_add_behavior(
    tmp_path: Path, signature: str, statement: str
) -> None:
    report = _scan(
        tmp_path,
        _FORWARDED
        | {
            "infrastructure/provider.py": f"""
            from dishka import Provider, provide
            from external import wrap
            from .repository import SqlJobs
            from ..domain.ports import Jobs, Session

            class Cached(Jobs):
                def __new__(cls, limit: int): return super().__new__(cls)
                def __init__(self, limit: int) -> None: pass

            @wrap
            class Wrapped(Jobs):
                def __init__(self, limit: int) -> None: pass

            class JobProvider(Provider):
                @provide
                def jobs(self, {signature}) -> Jobs:
                    {statement}
            """
        },
        "injection/prefer-static-provider",
    )
    assert report.diagnostics == ()
