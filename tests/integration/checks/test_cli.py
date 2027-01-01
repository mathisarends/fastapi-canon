import json
import runpy
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest
from fastapi.testclient import TestClient

import fastapi_canon.cli as canon_cli


@pytest.mark.parametrize(
    ("contract", "code", "http_status", "response_code"),
    [
        ("declared", None, 404, "missing"),
        ("undeclared", "CAN001", 404, "missing"),
        ("unmapped", "CAN002", 500, "internal_error"),
    ],
)
def test_source_contract_gaps_and_runtime_error_mapping_are_distinct(
    tmp_path: Path,
    contract: str,
    code: str | None,
    http_status: int,
    response_code: str,
) -> None:
    application = tmp_path / "application.py"
    missing_path = json.dumps(str(tmp_path / "absent.txt"))
    application.write_text(
        dedent(f"""
from pathlib import Path
from fastapi import FastAPI
from fastapi_canon import Router, Application, Error, ErrorOptions, Feature

class Missing(Exception): pass
missing = Error(error=Missing, status=404, code='missing', title='Missing')

def require_document() -> str:
    try:
        return Path({missing_path}).read_text(encoding='utf-8')
    except FileNotFoundError as error:
        raise Missing() from error

router = Router()
@router.get('/document', raises=[{"missing" if contract == "declared" else ""}])
def read_document() -> str:
    return require_document()

feature = Feature(
    name='files', routers=[router],
    raises=[{"missing" if contract == "undeclared" else ""}],
)
app = FastAPI()
Application(
    features=[feature], errors=ErrorOptions(type_base='urn:test:problem'),
).build(app)
"""),
        encoding="utf-8",
    )
    checked = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "fastapi_canon",
            "check",
            "errors",
            str(tmp_path),
            "--fail-on",
            "warning",
            "--require-complete",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert checked.returncode == int(code is not None), checked.stderr
    document = json.loads(checked.stdout)
    assert document["schema_version"] == 1
    (app_report,) = document["applications"]
    assert app_report["name"] == Path.cwd().name
    report = app_report["report"]
    (operation,) = report["operations"]
    assert operation["complete"]
    assert [finding["code"] for finding in operation["diagnostics"]] == (
        [] if code is None else [code]
    )

    app = runpy.run_path(str(application))["app"]
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/document")
    assert response.status_code == http_status
    assert response.json()["code"] == response_code


SHARED = """
from abc import ABC, abstractmethod
from dishka import Provider, Scope, provide
from fastapi_canon import Router, Error

class Missing(Exception): pass
class Conflict(Exception): pass

missing = Error(error=Missing, status=404, code='missing', title='Missing')
conflict = Error(error=Conflict, status=409, code='conflict', title='Conflict')

class Repository(ABC):
    @abstractmethod
    async def get(self) -> None: ...

class Service:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    async def run(self) -> None:
        await self._repository.get()

class ConflictingRepository(Repository):
    async def get(self) -> None:
        raise Conflict()

class SharedProvider(Provider):
    repository = provide(ConflictingRepository, provides=Repository, scope=Scope.REQUEST)

router = Router(raises=[conflict])

@router.get('/shared')
async def shared_endpoint() -> None:
    raise Missing()
"""

APPLICATION = """
from dishka import Provider, Scope, provide
from fastapi_canon import Router, Inject
from shared import Conflict, Missing, Repository, Service, missing

class {name}Repository(Repository):
    async def get(self) -> None:
        raise {error}()

class {name}Provider(Provider):
    repository = provide({name}Repository, provides=Repository, scope=Scope.REQUEST)

router = Router(raises=[missing])

@router.get('/')
async def endpoint(service: Inject[Service]) -> None:
    await service.run()
"""


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "shared.py").write_text(dedent(SHARED), encoding="utf-8")
    for name, error in (("alpha", "Missing"), ("beta", "Conflict")):
        source = tmp_path / name / "src"
        source.mkdir(parents=True)
        (source / f"{name}_app.py").write_text(
            dedent(APPLICATION.format(name=name.title(), error=error)),
            encoding="utf-8",
        )
        (tmp_path / name / "fastapi-canon.toml").write_text(
            dedent("""
            [checks.errors]
            roots = ["src"]
            reference-roots = ["../shared"]
            require-complete = true
            """),
            encoding="utf-8",
        )
    return tmp_path


def test_configured_applications_keep_their_bindings_and_report_together(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = canon_cli.main(
        [
            "check",
            "errors",
            "--config",
            str(repository / "beta" / "fastapi-canon.toml"),
            "--config",
            str(repository / "alpha" / "fastapi-canon.toml"),
            "--fail-on",
            "warning",
            "--format",
            "json",
        ]
    )

    document = json.loads(capsys.readouterr().out)
    assert status == 1
    assert document["schema_version"] == 1
    reports = {item["name"]: item["report"] for item in document["applications"]}
    assert list(reports) == ["beta", "alpha"]
    [beta] = reports["beta"]["operations"]
    [alpha] = reports["alpha"]["operations"]
    assert beta["function"] == "beta_app.endpoint"
    assert [item["code"] for item in beta["diagnostics"]] == ["CAN002"]
    assert alpha["function"] == "alpha_app.endpoint"
    assert alpha["complete"]
    assert alpha["diagnostics"] == []


def test_configured_external_packages_resolve_without_being_installed(
    repository: Path,
) -> None:
    source = repository / "alpha" / "src" / "alpha_app.py"
    source.write_text(
        source.read_text(encoding="utf-8")
        + dedent("""
        import absent_media

        @router.post('/stop')
        async def stop() -> None:
            absent_media.Pipeline().stop()
        """),
        encoding="utf-8",
    )
    config = repository / "alpha" / "fastapi-canon.toml"
    arguments = ["check", "errors", "--config", str(config)]

    assert canon_cli.main(arguments) == 1
    config.write_text(
        config.read_text(encoding="utf-8") + 'external = ["absent_media"]\n',
        encoding="utf-8",
    )
    assert canon_cli.main(arguments) == 0


@pytest.mark.parametrize(("threshold", "status"), [("error", 0), ("warning", 1)])
def test_default_config_and_command_line_use_the_same_threshold(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    threshold: str,
    status: int,
) -> None:
    monkeypatch.chdir(repository / "beta")
    path = Path("fastapi-canon.toml")
    path.write_text(
        path.read_text(encoding="utf-8") + f'fail-on = "{threshold}"\n',
        encoding="utf-8",
    )
    assert canon_cli.main(["check", "errors", "--format", "json"]) == status
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == 1
    (app,) = result["applications"]
    assert app["name"] == "beta"
    assert app["report"]["contract_gaps"] == 1
    assert canon_cli.main(["check", "errors", "--fail-on", "warning"]) == 1


@pytest.mark.parametrize("explicit", [False, True])
def test_reference_root_extends_configured_references(
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    explicit: bool,
) -> None:
    project = repository / "alpha"
    extra = repository / "extra"
    extra.mkdir()
    (extra / "validation.py").write_text(
        "from shared import Conflict\n\ndef validate() -> None:\n    raise Conflict()\n",
        encoding="utf-8",
    )
    source = project / "src/alpha_app.py"
    source.write_text(
        "from validation import validate\n"
        + source.read_text(encoding="utf-8")
        + "    validate()\n",
        encoding="utf-8",
    )
    config = project / "fastapi-canon.toml"
    config.write_text(
        config.read_text(encoding="utf-8") + 'fail-on = "warning"\n', encoding="utf-8"
    )
    monkeypatch.chdir(repository if explicit else project)
    options = ["--config", "alpha/fastapi-canon.toml"] if explicit else []
    status = canon_cli.main(
        [
            "check",
            "errors",
            *options,
            "--reference-root",
            "extra" if explicit else "../extra",
            "--format",
            "json",
        ]
    )
    assert status == 1
    (app,) = json.loads(capsys.readouterr().out)["applications"]
    assert app["name"] == "alpha"
    (operation,) = app["report"]["operations"]
    assert operation["complete"]
    assert [item["code"] for item in operation["diagnostics"]] == ["CAN002"]


def test_invalid_source_still_reports_the_check_envelope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "invalid.py").write_text("def fail(:", encoding="utf-8")
    status = canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
    assert status == 2
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == 1
    assert data["applications"][0]["report"]["error"]


def test_reference_root_resolves_definitions_from_the_command_line(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = canon_cli.main(
        [
            "check",
            "errors",
            str(repository / "alpha" / "src"),
            "--reference-root",
            str(repository / "shared"),
            "--fail-on",
            "warning",
            "--require-complete",
        ]
    )

    assert status == 0
    assert "Analyzed 1 operations; 0 contract gaps; 0 incomplete operations." in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize(
    ("arguments", "setting", "cause"),
    [
        (["alpha/src"], "", "cannot be combined"),
        ([], 'unknown = "x"', "unknown settings in checks.errors: unknown"),
        ([], 'fail-on = "everything"', "checks.errors.fail-on"),
        ([], "strict = true", "unknown settings in checks.errors: strict"),
        ([], 'roots = ["absent"]', "is not a directory"),
        ([], 'reference-roots = ["src"]', "duplicate module 'alpha_app'"),
        ([], 'external = ["gi.repository"]', "must name top-level packages"),
        ([], 'external = ["alpha_app"]', "external packages are in the source roots"),
        (["--config", "beta/fastapi-canon.toml"], "", "duplicate application name"),
    ],
)
def test_invalid_configured_checks_exit_two_and_name_the_cause(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    setting: str,
    cause: str,
) -> None:
    monkeypatch.chdir(repository)
    if setting:
        key = setting.partition(" ")[0]
        lines = [
            line
            for line in (repository / "alpha" / "fastapi-canon.toml")
            .read_text(encoding="utf-8")
            .splitlines()
            if not line.startswith(f"{key} ")
        ]
        (repository / "alpha" / "fastapi-canon.toml").write_text(
            "\n".join([*lines, setting]), encoding="utf-8"
        )
    (repository / "beta" / "fastapi-canon.toml").write_text(
        'name = "alpha"\n'
        + (repository / "beta" / "fastapi-canon.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    try:
        status = canon_cli.main(
            ["check", "errors", "--config", "alpha/fastapi-canon.toml", *arguments]
        )
    except SystemExit as exited:
        status = exited.code

    assert status == 2
    assert cause in capsys.readouterr().err


REVIEW = """
[[{table}.reviewed]]
operations = ["beta_app.endpoint"]
errors = ["shared.Conflict"]
through = "{through}"
reason = "Conflicts are retried by the caller."
"""


def review(application: Path, *, through: str, name: str = "fastapi-canon.toml") -> str:
    table = "checks.errors"
    settings = (application / "fastapi-canon.toml").read_text(encoding="utf-8")
    if name == "pyproject.toml":
        table = f"tool.fastapi-canon.{table}"
        settings = settings.replace("[checks.errors]", f"[{table}]")
    (application / name).write_text(
        settings + REVIEW.format(table=table, through=through), encoding="utf-8"
    )
    return str(application / name)


@pytest.mark.parametrize(
    ("setting", "arguments", "status"),
    [
        ("", [], 0),
        ('fail-on = "warning"', [], 0),
        ('fail-on = "note"', [], 1),
        ('fail-on = "note"', ["--fail-on", "warning"], 1),
        ("", ["--fail-on", "note"], 1),
    ],
)
def test_unused_declarations_fail_only_at_the_note_threshold(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    arguments: list[str],
    status: int,
) -> None:
    application = repository / "alpha"
    source = application / "src" / "alpha_app.py"
    source.write_text(
        source.read_text(encoding="utf-8")
        .replace("import Conflict,", "import conflict, Conflict,")
        .replace("@router.get('/')", "@router.get('/', raises=[conflict])"),
        encoding="utf-8",
    )
    config = application / "fastapi-canon.toml"
    config.write_text(config.read_text(encoding="utf-8") + setting, encoding="utf-8")

    assert (
        canon_cli.main(["check", "errors", "--config", str(config), *arguments])
        == status
    )
    assert "CAN004 [alpha_app.endpoint] shared.conflict is declared" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize(
    ("through", "status", "line"),
    [
        (
            "beta_app.BetaRepository.get",
            0,
            "beta_app.endpoint shared.Conflict (Conflicts are retried by the caller.)",
        ),
        (
            "beta_app.BetaRepository.removed",
            1,
            "Stale reviewed entry matches no finding: any operation shared.Conflict "
            "through beta_app.BetaRepository.removed",
        ),
    ],
    ids=["matching", "stale"],
)
def test_reviewed_entry_may_leave_out_its_operations(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    through: str,
    status: int,
    line: str,
) -> None:
    config = Path(review(repository / "beta", through=through))
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            'operations = ["beta_app.endpoint"]\n', ""
        ),
        encoding="utf-8",
    )
    arguments = ["check", "errors", "--config", str(config), "--fail-on", "warning"]

    assert canon_cli.main(arguments) == status
    assert line in capsys.readouterr().out


@pytest.mark.parametrize("name", ["fastapi-canon.toml", "pyproject.toml"])
def test_reviewed_entry_accepts_exactly_the_matching_finding(
    repository: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    config = review(
        repository / "beta", through="beta_app.BetaRepository.get", name=name
    )
    arguments = ["check", "errors", "--config", config, "--fail-on", "warning"]

    status = canon_cli.main([*arguments, "--format", "json"])
    report = json.loads(capsys.readouterr().out)["applications"][0]["report"]
    canon_cli.main(arguments)
    text = capsys.readouterr().out

    assert status == 0
    assert report["operations"][0]["diagnostics"] == []
    assert report["contract_gaps"] == 0 and report["stale_reviews"] == []
    assert report["reviewed"] == [
        {
            "operation": "beta_app.endpoint",
            "error": "shared.Conflict",
            "through": "beta_app.BetaRepository.get",
            "reason": "Conflicts are retried by the caller.",
        }
    ]
    assert (
        "beta_app.endpoint shared.Conflict (Conflicts are retried by the caller.)"
    ) in text


def test_stale_reviewed_entry_fails_the_run_and_is_named(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = review(repository / "beta", through="beta_app.BetaRepository.removed")

    status = canon_cli.main(["check", "errors", "--config", config])

    output = capsys.readouterr().out
    assert status == 1
    assert "CAN002 [beta_app.endpoint] shared.Conflict" in output
    assert (
        "Stale reviewed entry matches no finding: beta_app.endpoint shared.Conflict "
        "through beta_app.BetaRepository.removed"
    ) in output


@pytest.mark.parametrize(
    ("entry", "cause"),
    [
        ("reviewed = 1", "checks.errors.reviewed must be an array of tables"),
        (
            '[[checks.errors.reviewed]]\noperations = ["a"]\nerrors = ["b"]\nthrough = "c"',
            "checks.errors.reviewed.reason must be a nonempty string",
        ),
        (
            '[[checks.errors.reviewed]]\noperations = []\nerrors = ["b"]\nthrough = "c"\nreason = "d"',
            "checks.errors.reviewed needs operations and errors",
        ),
        (
            '[[checks.errors.reviewed]]\noperations = "a"\nerrors = ["b"]\nthrough = "c"\nreason = "d"',
            "checks.errors.reviewed.operations must be unique nonempty strings",
        ),
        (
            '[[checks.errors.reviewed]]\noperations = ["a"]\nerrors = ["*"]\nthrough = "c"\nreason = "d"\nid = "e"',
            "unknown settings in checks.errors.reviewed: id",
        ),
    ],
)
def test_invalid_reviewed_entries_exit_two_and_name_the_cause(
    repository: Path, capsys: pytest.CaptureFixture[str], entry: str, cause: str
) -> None:
    config = repository / "beta" / "fastapi-canon.toml"
    config.write_text(
        config.read_text(encoding="utf-8") + entry + "\n", encoding="utf-8"
    )

    with pytest.raises(SystemExit) as exited:
        canon_cli.main(["check", "errors", "--config", str(config)])

    assert exited.value.code == 2
    assert cause in capsys.readouterr().err


def test_reviewed_entry_of_an_incomplete_operation_is_not_stale(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    application = repository / "beta" / "src" / "beta_app.py"
    application.write_text(
        application.read_text(encoding="utf-8")
        .replace(
            "router = Router(", "EXTRA = [missing] if missing else []\nrouter = Router("
        )
        .replace("@router.get('/')", "@router.get('/', raises=EXTRA)"),
        encoding="utf-8",
    )
    config = review(repository / "beta", through="beta_app.BetaRepository.get")
    settings = Path(config)
    settings.write_text(
        settings.read_text(encoding="utf-8").replace("require-complete = true\n", ""),
        encoding="utf-8",
    )
    arguments = ["check", "errors", "--config", config, "--fail-on", "warning"]

    status = canon_cli.main([*arguments, "--format", "json"])
    report = json.loads(capsys.readouterr().out)["applications"][0]["report"]
    canon_cli.main(arguments)
    text = capsys.readouterr().out

    assert status == 0
    assert report["incomplete_operations"] == 1
    assert report["stale_reviews"] == [] and report["reviewed"] == []
    assert [item["operation"] for item in report["unverified_reviews"]] == [
        "beta_app.endpoint"
    ]
    assert (
        "Reviewed entry not checked, beta_app.endpoint is incomplete: shared.Conflict"
    ) in text
