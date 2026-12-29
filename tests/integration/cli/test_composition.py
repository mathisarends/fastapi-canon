import json
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

from fastapi_canon.cli.composition import main


@pytest.fixture
def application_module(tmp_path: Path) -> Path:
    (tmp_path / "diagnostic_app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import public, Composition, Error, Feature, Router

        invalid = Error(error=ValueError, status=422, code="invalid_input", detail=str)
        router = Router(requires=public, prefix="/projects", raises=[invalid])
        router.get("/{project_id}", operation_id="projects.get")(lambda project_id: project_id)
        composition = Composition(features=(Feature(name="projects", routers=[router]),))

        def create_app():
            return composition.build(FastAPI())

        app = create_app()
    """),
        encoding="utf-8",
    )
    return tmp_path


def _report(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    (application,) = document["applications"]
    assert application["name"]
    report = application["report"]
    assert isinstance(report, dict)
    return report


def test_cli_inspect_uses_the_installed_snapshot_as_json(
    application_module: Path,
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "inspect",
            "--app",
            "diagnostic_app:app",
            "--format",
            "json",
        ],
        cwd=application_module,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["schema_version"] == 3
    assert document["operations"][0]["path"] == "/projects/{project_id}"
    assert document["operations"][0]["feature_name"] == "projects"
    assert document["operations"][0]["operation_id"] == "projects.get"


def test_cli_inspect_lists_every_websocket_path_and_late_methods(
    tmp_path: Path,
) -> None:
    (tmp_path / "websocket_app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import public, Composition, Feature, Router, WebSocket

        from collections.abc import AsyncIterator

        tasks = Router(requires=public, namespace="tasks")
        projects = Router(namespace="projects", websocket=WebSocket("/first", requires=public))
        members = Router(namespace="members", websocket=WebSocket("/second", requires=public))

        @projects.ws.stream(requires=public)
        async def updates() -> AsyncIterator[int]:
            yield 1

        @projects.ws.method(requires=public)
        async def read() -> str:
            return "first"

        @tasks.ws.method()
        async def list_tasks() -> str:
            return "list"

        @members.ws.method(requires=public)
        async def invite() -> str:
            return "invited"

        projects.include_router(tasks)
        router = Router(requires=public, prefix="/projects", include=[projects, members])

        @router.socket("/messages")
        async def messages(message: str) -> str:
            return message

        @router.stream("/frames")
        async def frames() -> AsyncIterator[bytes]:
            yield b"frame"

        feature = Feature(name="projects", routers=[router])

        @projects.ws.method(requires=public)
        async def update() -> str:
            return "second"

        @tasks.ws.method()
        async def archive() -> str:
            return "archived"

        composition = Composition(
            websocket=WebSocket(requires=public),
            features=[feature],
            router_factory=lambda: Router(prefix="/api"),
        )

        def create_app():
            return composition.build(FastAPI())
        """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "inspect",
            "--app",
            "websocket_app:create_app",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["websockets"] == [
        {
            "kind": "connection",
            "streams": ["projects.updates"],
            "path": "/api/projects/first",
            "methods": ["projects.read", "tasks.list_tasks"],
            "methods_added_late": ["projects.update", "tasks.archive"],
        },
        {
            "kind": "connection",
            "streams": [],
            "path": "/api/projects/second",
            "methods": ["members.invite"],
            "methods_added_late": [],
        },
        {
            "path": "/api/projects/messages",
            "kind": "socket",
            "streams": [],
            "methods": [],
            "methods_added_late": [],
        },
        {
            "path": "/api/projects/frames",
            "kind": "binary_stream",
            "streams": [],
            "methods": [],
            "methods_added_late": [],
        },
    ]


def test_cli_inspect_accepts_a_factory(application_module: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "inspect",
            "--app",
            "diagnostic_app:create_app",
        ],
        cwd=application_module,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Feature projects" in result.stdout
    assert "GET /projects/{project_id} [projects.get]" in result.stdout


def test_cli_inspect_lists_ports_without_loading_adapters_of_disabled_telemetry(
    tmp_path: Path,
) -> None:
    distribution = tmp_path / "broken_adapter-1.0.dist-info"
    distribution.mkdir()
    (distribution / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: broken-adapter\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (distribution / "entry_points.txt").write_text(
        "[fastapi_canon.telemetry_resources]\nbroken = broken_adapter:Adapter\n",
        encoding="utf-8",
    )
    (tmp_path / "broken_adapter.py").write_text(
        "raise RuntimeError('adapter loaded')\n", encoding="utf-8"
    )
    (tmp_path / "traced_app.py").write_text(
        dedent("""
        from dishka import Provider, Scope
        from fastapi import FastAPI
        from fastapi_canon import Composition, Feature
        from fastapi_canon.integrations import Telemetry

        class Quotes:
            async def latest(self) -> None:
                pass

        ports = Provider(scope=Scope.APP)
        ports.provide(Quotes)
        app = Composition(
            features=[Feature(name="trading", providers=[ports])],
            telemetry=Telemetry.disabled(),
        ).build(FastAPI())
    """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "fastapi_canon", "inspect", "--app", "traced_app:app"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "  port without instrumentation: traced_app.Quotes" in result.stdout


@pytest.mark.parametrize(
    ("options", "expected"), [([], 0), (["--fail-on", "warning"], 1)]
)
def test_cli_check_warning_exit_policy(
    application_module: Path, options: list[str], expected: int
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--composition",
            "diagnostic_app:composition",
            "--format",
            "json",
            *options,
        ],
        cwd=application_module,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == expected, result.stderr
    document = _report(result)
    assert document["complete"] is True
    assert document["has_errors"] is False
    assert document["issues"][0]["code"] == "canon.errors.W001"
    assert document["issues"][0]["feature_names"] == ["projects"]


def test_cli_check_reports_a_conflict_before_application_installation(
    tmp_path: Path,
) -> None:
    (tmp_path / "invalid_app.py").write_text(
        dedent("""
        from fastapi_canon import public, Composition, Feature, Router
        first = Router(requires=public)
        second = Router(requires=public)
        first.get("/first", operation_id="duplicate")(lambda: "first")
        second.get("/second", operation_id="duplicate")(lambda: "second")
        composition = Composition(features=(Feature(name="first", routers=[first]), Feature(name="second", routers=[second])))
    """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--composition",
            "invalid_app:composition",
            "--format",
            "json",
            "--require-complete",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    report = _report(result)
    assert report["has_errors"] is True
    assert report["complete"] is False
    assert report["issues"][0]["feature_names"] == ["first", "second"]
    assert report["issues"][0]["locations"] == ["GET /first", "GET /second"]


@pytest.mark.parametrize(
    "target",
    [["--composition", "downloads:composition"], ["--app", "downloads:app"]],
    ids=["preflight", "installed"],
)
def test_cli_warns_about_a_raw_get_with_no_documented_content(
    tmp_path: Path, target: list[str]
) -> None:
    (tmp_path / "downloads.py").write_text(
        dedent("""
        from fastapi import APIRouter, FastAPI, Response
        from fastapi_canon import public, Router, CanonResponse, Composition, Feature

        def download() -> Response:
            raise AssertionError("the check must not run the handler")

        native = APIRouter()
        native.get("/ambiguous", operation_id="files.raw")(download)
        native.get("/documented", operation_id="files.native", responses={
            200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}
        })(download)
        native.get("/extra", operation_id="files.extra", openapi_extra={"responses": {
            "200": {"content": {"image/png": {}}}
        }})(download)
        native.get("/no-content", operation_id="files.no_content", status_code=205)(download)
        native.head("/head", operation_id="files.head")(download)
        native.get("/hidden", operation_id="files.hidden", include_in_schema=False)(download)

        router = Router(requires=public)
        router.include_router(native, prefix="/files", default_response_class=Response)
        router.get("/empty", operation_id="files.empty", response=CanonResponse.empty(status=200))(download)
        router.get("/binary", operation_id="files.binary", response=CanonResponse.binary("application/pdf"))(download)
        composition = Composition(features=[Feature(name="files", routers=[router])])
        app = composition.build(FastAPI())
        """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            *target,
            "--fail-on",
            "warning",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    report = _report(result)
    assert report["complete"] is True
    assert report["has_errors"] is False
    (issue,) = report["issues"]
    assert issue["code"] == "canon.contracts.W001"
    assert issue["severity"] == "warning"
    assert issue["locations"] == ["GET /files/ambiguous"]
    assert "files.raw" in issue["message"]
    assert "200" in issue["message"]
    assert "content" in issue["message"]
    assert 'CanonResponse.binary("*/*", status=200)' in issue["hint"]


def _check_owned_target(
    tmp_path: Path, target: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    (tmp_path / "owned.py").write_text(
        dedent("""
        import asyncio
        from collections.abc import Iterator
        from contextlib import asynccontextmanager
        from pathlib import Path
        from dishka import Provider, Scope, provide
        from fastapi import FastAPI
        from fastapi_canon import Composition, Feature, check_app
        from fastapi_canon.integration import Integration

        def record(event):
            with Path("events").open("a") as out:
                print(event, file=out)

        class Resources(Provider):
            @provide(scope=Scope.APP)
            def resource(self) -> Iterator[str]:
                yield "available"
                record("released")

        class Cleanup(Integration):
            def finalizer(self):
                return self.close

            def close(self):
                record("finalized")

        class FailingCleanup(Cleanup):
            def close(self):
                super().close()
                raise RuntimeError("cleanup failed")

        @asynccontextmanager
        async def lifespan(app):
            record("started")
            yield

        def create_app(cleanup=Cleanup):
            feature = Feature(name="test", providers=[Resources()])
            app = Composition(features=[feature], integrations=[cleanup()]).build(
                FastAPI(lifespan=lifespan)
            )
            assert asyncio.run(app.state.dishka_container.get(str)) == "available"
            return app

        def conflicting_app():
            app = create_app()
            app.get("/first", operation_id="duplicate")(lambda: 1)
            app.get("/second", operation_id="duplicate")(lambda: 2)
            return app

        def failing_app():
            return create_app(FailingCleanup)

        bare = FastAPI()
        app = create_app()
        assert check_app(app).complete
        assert asyncio.run(app.state.dishka_container.get(str)) == "available"
        """),
        encoding="utf-8",
    )
    log = tmp_path / "events"
    log.touch()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--app",
            f"owned:{target}",
            "--require-complete",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, log


@pytest.mark.parametrize(
    ("target", "status", "complete", "events"),
    [
        pytest.param("create_app", 0, True, ["released", "finalized"], id="create_app"),
        pytest.param(
            "conflicting_app", 1, False, ["released", "finalized"], id="conflicting_app"
        ),
        pytest.param("app", 0, True, [], id="app"),
    ],
)
def test_cli_checks_installed_apps_and_releases_only_factory_resources(
    tmp_path: Path, target: str, status: int, complete: bool, events: list[str]
) -> None:
    result, log = _check_owned_target(tmp_path, target)
    assert result.returncode == status, result.stdout + result.stderr
    report = _report(result)
    assert report["complete"] is complete
    assert report["has_errors"] is not complete
    assert log.read_text().splitlines() == events


def test_cli_reports_factory_cleanup_failures_after_releasing_resources(
    tmp_path: Path,
) -> None:
    result, log = _check_owned_target(tmp_path, "failing_app")
    assert result.returncode == 2, result.stdout + result.stderr
    assert _report(result) == {
        "error": "Cannot close app from factory 'owned:failing_app' (RuntimeError)"
    }
    assert result.stderr == ""
    assert log.read_text().splitlines() == ["released", "finalized"]


def test_cli_rejects_apps_without_a_composition(tmp_path: Path) -> None:
    result, log = _check_owned_target(tmp_path, "bare")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "Build a Composition" in _report(result)["error"]
    assert log.read_text().splitlines() == []


def test_cli_rejects_targets_without_an_installed_composition(
    application_module: Path,
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "inspect",
            "--app",
            "diagnostic_app:composition",
            "--format",
            "json",
        ],
        cwd=application_module,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2
    assert "FastAPI application" in json.loads(result.stdout)["error"]


def _check_collisions(
    tmp_path: Path, namespace: str | None, output_format: str
) -> subprocess.CompletedProcess[str]:
    (tmp_path / "collision.py").write_text(
        dedent(f"""
        from collections.abc import AsyncIterator
        from fastapi.sse import EventSourceResponse
        from fastapi_canon import Router, Composition, Feature, public

        first = Router(requires=public, namespace={namespace!r}, prefix="/projects")
        second = Router(requires=public, namespace={namespace!r}, prefix="/archive")
        @first.get("/current")
        def events() -> str:
            return "current"
        @second.get("/events", response_class=EventSourceResponse)
        async def events() -> AsyncIterator[str]:
            yield "updated"
        parent = Router(namespace="ignored", prefix="/v1")
        parent.include_router(second)
        composition = Composition(features=[
            Feature(name="projects", routers=[first]),
            Feature(name="archive", routers=[parent]),
        ])
        """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--composition",
            "collision:composition",
            "--format",
            output_format,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    return result


@pytest.mark.parametrize(
    ("namespace", "identity"),
    [
        pytest.param(None, "events", id="default-namespace"),
        pytest.param("projects", "projects.events", id="router-namespace"),
    ],
)
def test_cli_reports_automatic_http_sse_id_collisions_as_json(
    tmp_path: Path, namespace: str | None, identity: str
) -> None:
    result = _check_collisions(tmp_path, namespace, "json")
    report = _report(result)
    assert report["has_errors"] is True
    (issue,) = report["issues"]
    assert issue["code"] == "canon.routing.E002"
    assert issue["message"] == f"Duplicate operation ID {identity!r}"
    assert issue["feature_names"] == ["projects", "archive"]
    assert issue["locations"] == ["GET /projects/current", "GET /v1/archive/events"]
    assert "operation_id" in issue["hint"]


@pytest.mark.parametrize(
    ("namespace", "identity"),
    [
        pytest.param(None, "events", id="default-namespace"),
        pytest.param("projects", "projects.events", id="router-namespace"),
    ],
)
def test_cli_reports_automatic_http_sse_id_collisions_as_text(
    tmp_path: Path, namespace: str | None, identity: str
) -> None:
    result = _check_collisions(tmp_path, namespace, "text")
    assert f"canon.routing.E002: Duplicate operation ID {identity!r}" in result.stdout
    assert "GET /projects/current" in result.stdout
    assert "GET /v1/archive/events" in result.stdout
    assert "operation_id" in result.stdout


def test_cli_checks_configured_applications_in_separate_processes(
    application_module: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    (application_module / "fastapi-canon.toml").write_text(
        dedent("""
        name = "warned"
        [checks.composition]
        app = "diagnostic_app:create_app"
        fail-on = "warning"
        """),
        encoding="utf-8",
    )
    clean = tmp_path_factory.mktemp("clean")
    (clean / "diagnostic_app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import Composition

        def create_app():
            return Composition().build(FastAPI())
        """),
        encoding="utf-8",
    )
    (clean / "fastapi-canon.toml").write_text(
        '[codegen]\napp = "diagnostic_app:create_app"\n', encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--config",
            str(application_module / "fastapi-canon.toml"),
            "--config",
            str(clean / "fastapi-canon.toml"),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stderr
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    reports = {item["name"]: item["report"] for item in document["applications"]}
    assert list(reports) == ["warned", clean.name]
    assert [issue["code"] for issue in reports["warned"]["issues"]] == [
        "canon.errors.W001"
    ]
    assert reports[clean.name]["issues"] == []
    assert reports[clean.name]["complete"] is True


def test_cli_rejects_several_configurations_with_an_explicit_application(
    application_module: Path,
) -> None:
    (application_module / "fastapi-canon.toml").write_text(
        '[checks.composition]\napp = "diagnostic_app:app"\n', encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--config",
            "fastapi-canon.toml",
            "--config",
            "another.toml",
            "--app",
            "diagnostic_app:app",
        ],
        cwd=application_module,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 2
    assert "--app needs a single --config" in result.stderr


@pytest.mark.parametrize(
    "contents",
    [
        'tool = "fastapi-canon"',
        '[tool]\nfastapi-canon = "app"',
        '[tool.fastapi-canon.checks.composition]\napp = "app:app"\nfail-on = ["warning"]',
    ],
)
def test_invalid_pyproject_check_returns_a_json_diagnostic(
    tmp_path: Path, contents: str
) -> None:
    config = tmp_path / "pyproject.toml"
    config.write_text(contents, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--config",
            str(config),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 2
    assert str(config) in _report(result)["error"]


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(["--composition", "opaque_app:composition"], id="composition"),
        pytest.param(["--app", "opaque_app:create_app"], id="app"),
    ],
)
def test_cli_reports_the_same_coverage_for_a_composition_and_its_app(
    tmp_path: Path, target: list[str]
) -> None:
    _write_opaque_app(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            *target,
            "--require-complete",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    report = _report(result)
    assert report["complete"] is False
    assert {
        "name": "providers.http:projects:GET:/projects/messages",
        "status": "skipped",
        "reason": "opaque_app.OpaqueRoute resolves these dependencies itself",
    } in report["checks"]


def test_cli_accepts_sockets_with_complete_checks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "socket_app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import public, Composition, Feature, Inject, Router
        from fastapi_canon.websockets import Socket

        router = Router(requires=public, namespace="things")

        @router.socket("/feed")
        async def feed(socket: Inject[Socket]) -> None:
            await socket.send("x")

        feature = Feature(name="things", routers=[router])
        app = Composition(features=[feature]).build(FastAPI())
        """),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    assert main(["--app", "socket_app:app", "--require-complete"]) == 0
    assert "providers.websocket:things:/feed:things.feed: passed" in (
        capsys.readouterr().out
    )


def test_cli_prints_why_a_check_is_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "blocked_app.py").write_text(
        dedent("""
        from dishka import Provider, Scope
        from fastapi_canon import Composition, Feature

        class Broken(Provider):
            scope = Scope.APP

        def build(missing: int) -> str:
            return str(missing)

        provider = Broken()
        provider.provide(build)
        composition = Composition(features=[Feature(name="a", providers=[provider])])
        """),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    assert main(["--composition", "blocked_app:composition"]) == 1
    assert (
        "providers.lifespan: skipped (Did not pass: providers)\n"
        in capsys.readouterr().out
    )


def _write_opaque_app(directory: Path) -> None:
    (directory / "opaque_app.py").write_text(
        dedent("""
        from inspect import Signature

        from fastapi import APIRouter, FastAPI
        from fastapi.routing import APIRoute
        from fastapi_canon import Composition, Feature, Inject

        class OpaqueRoute(APIRoute):
            def __init__(self, path, endpoint, **options):
                async def resolved(): ...
                resolved.__signature__ = Signature()
                resolved.__wrapped__ = endpoint
                super().__init__(path, resolved, **options)

        router = APIRouter(prefix="/projects", route_class=OpaqueRoute)

        @router.get("/messages")
        async def messages(service: Inject[int]) -> str:
            return "message"

        composition = Composition(features=[Feature(name="projects", routers=[router])])

        def create_app():
            return composition.build(FastAPI())
        """),
        encoding="utf-8",
    )


def _inspect_gated_app(tmp_path: Path, output: str) -> str:
    (tmp_path / "gated_app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import (
            public,
            Composition, Error, Feature, Router, WebSocket, authenticated
        )

        class LoginRequired(Exception): ...
        class User: ...

        @authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
        async def signed_in() -> User:
            return User()

        sessions = Router(prefix="/sessions", namespace="sessions", requires=signed_in)
        options = Router(requires=public, prefix="/options", namespace="llm")
        chat = Router(namespace="chat", websocket=WebSocket("/ws"))

        @sessions.get("")
        async def list_sessions() -> list[str]:
            return []

        @options.get("")
        async def list_options() -> list[str]:
            return []

        @chat.ws.method(requires=public)
        async def read() -> str:
            return "message"

        sessions.include_router(chat)
        app = Composition(features=[
            Feature(name="sessions", routers=[sessions]),
            Feature(name="llm", routers=[options]),
        ]).build(FastAPI())
        """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "inspect",
            "--app",
            "gated_app:app",
            "--format",
            output,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_cli_inspect_prints_the_gates_of_each_operation(tmp_path: Path) -> None:
    output = _inspect_gated_app(tmp_path, "text")

    described = [
        line
        for line in output.splitlines()
        if not line.startswith(("    dependency:", "    error:"))
    ]
    assert described == [
        "Feature sessions",
        "  GET /sessions [sessions.list_sessions]",
        "    gates: signed_in",
        "  WEBSOCKET /sessions/ws [chat.read]",
        "    gates: signed_in",
        "Feature llm",
        "  GET /options [llm.list_options]",
        "    gates: none",
        "WebSocket connection /sessions/ws",
        "  method: chat.read",
    ]


def test_cli_inspect_exports_the_gates_of_each_operation_as_json(
    tmp_path: Path,
) -> None:
    sessions, llm = json.loads(_inspect_gated_app(tmp_path, "json"))["features"]

    assert sessions["operations"][0]["gates"] == ["signed_in"]
    assert sessions["websocket_operations"][0]["gates"] == ["signed_in"]
    assert sessions["websocket_operations"][0]["operation_id"] == "chat.read"
    assert llm["operations"][0]["gates"] == []


def _inspect_mcp_app(tmp_path: Path, output: str) -> str:
    (tmp_path / "mcp_app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import Composition, Error, Feature, Router, gate
        from fastapi_canon.integrations import Mcp

        class RoomMissing(Exception): ...

        room_missing = Error(error=RoomMissing, status=404, code="room_missing")

        @gate()
        def owner() -> bool:
            return True

        rooms = Router(namespace="rooms")

        @rooms.mcp.tool(requires=owner, raises=[room_missing])
        async def play(room: str) -> str:
            return room

        app = Composition(
            features=[Feature(name="rooms", routers=[rooms])], mcp=Mcp()
        ).build(FastAPI())
        """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "inspect",
            "--app",
            "mcp_app:app",
            "--format",
            output,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_cli_inspect_prints_mcp_operations_and_the_endpoint(tmp_path: Path) -> None:
    assert _inspect_mcp_app(tmp_path, "text").splitlines() == [
        "Feature rooms",
        "  MCP tool rooms_play",
        "    gates: owner",
        "    error: room_missing 404 (operation)",
        "    error: forbidden 403 (operation.requires)",
        "MCP endpoint /mcp (no authentication)",
    ]


def test_cli_inspect_exports_mcp_operations_as_json(tmp_path: Path) -> None:
    document = json.loads(_inspect_mcp_app(tmp_path, "json"))

    [operation] = document["features"][0]["mcp_operations"]
    assert (operation["kind"], operation["name"], operation["gates"]) == (
        "tool",
        "rooms_play",
        ["owner"],
    )
    assert [error["code"] for error in operation["errors"]] == [
        "room_missing",
        "forbidden",
    ]
    assert document["mcp_endpoints"] == [{"path": "/mcp", "authenticated": False}]


def _check_json(directory: Path, target: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--app",
            target,
            "--format",
            "json",
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_app_override_keeps_configured_warning_policy(application_module: Path) -> None:
    (application_module / "fastapi-canon.toml").write_text(
        'name = "warned"\napp = "missing:app"\n'
        '[checks.composition]\nfail-on = "warning"\n',
        encoding="utf-8",
    )
    result = _check_json(application_module, "diagnostic_app:app")
    assert result.returncode == 1, result.stdout + result.stderr
    assert _report(result)["issues"][0]["code"] == "canon.errors.W001"
    assert json.loads(result.stdout)["applications"][0]["name"] == "warned"


def test_app_override_keeps_configured_completion_policy(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.fastapi-canon.checks.composition]\n"
        'app = "missing:app"\nrequire-complete = true\n',
        encoding="utf-8",
    )
    _write_opaque_app(tmp_path)
    result = _check_json(tmp_path, "opaque_app:create_app")
    assert result.returncode == 1, result.stdout + result.stderr
    assert not _report(result)["complete"]


def test_runtime_failure_during_app_analysis_has_a_safe_json_report(
    tmp_path: Path,
) -> None:
    (tmp_path / "broken_state.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import Composition

        class State:
            def __getattr__(self, name):
                raise RuntimeError("private-runtime-value")

        app = Composition().build(FastAPI())
        app.state = State()
        """),
        encoding="utf-8",
    )
    result = _check_json(tmp_path, "broken_state:app")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "RuntimeError" in _report(result)["error"]
    assert "Traceback" not in result.stderr
    assert "private-runtime-value" not in result.stdout + result.stderr


def test_unserializable_finding_returns_a_json_error(tmp_path: Path) -> None:
    (tmp_path / "broken_report.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import Composition
        from fastapi_canon.diagnostics import CheckIssue
        from fastapi_canon.integration import Integration

        class BrokenReport(Integration):
            def prepare(self, context):
                context.report(CheckIssue(
                    "demo.W001", "Invalid location", "Use a string.",
                    severity="warning", locations=(object(),),
                ))

        app = Composition(integrations=[BrokenReport()]).build(FastAPI())
        """),
        encoding="utf-8",
    )
    result = _check_json(tmp_path, "broken_report:app")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "TypeError" in _report(result)["error"]
    assert "Traceback" not in result.stderr


def test_cli_lists_uncovered_operations_with_declaration_sites(tmp_path: Path) -> None:
    (tmp_path / "access_app.py").write_text(
        dedent("""\
        from fastapi_canon import Composition, Feature, Router, public

        router = Router(prefix="/projects")

        @router.get("/live", requires=public)
        async def live() -> str:
            return "ok"

        @router.get("/private", operation_id="projects.read")
        async def read() -> str:
            return "private"

        composition = Composition(features=[Feature(name="projects", routers=[router])])
        """),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--composition",
            "access_app:composition",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    report = _report(result)
    [issue] = report["issues"]
    assert issue["code"] == "canon.access.E001"
    assert "projects.read" in issue["message"]
    assert "access_app.py:9" in issue["locations"][0]
    assert "requires=public" in issue["hint"]
