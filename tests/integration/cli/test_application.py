"""CLI targets share bounded loading, factory and diagnostic behavior."""

import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest


@pytest.fixture
def application_module(tmp_path: Path) -> Path:
    (tmp_path / "targets.py").write_text(
        dedent("""
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from fastapi import Depends, FastAPI
        from fastapi_canon import APIRouter, Composition, Feature

        calls = 0
        @asynccontextmanager
        async def lifespan(app):
            raise RuntimeError('private-runtime-value')
            yield
        def runtime_dependency():
            raise RuntimeError('private-runtime-value')
        router = APIRouter(namespace='demo')
        @router.get('/ping', dependencies=[Depends(runtime_dependency)])
        def ping() -> str: return 'pong'
        composition = Composition(features=[Feature(name='demo', routers=[router])])
        class Application(FastAPI):
            async def __call__(self, scope, receive, send):
                raise AssertionError('Do not call an app instance')
        def make():
            return composition.build(Application(lifespan=lifespan))
        app = make()
        def factory():
            from factory_support import VALUE
            assert VALUE == 'configured'
            global calls
            calls += 1
            assert calls == 1, 'Factory called twice'
            return make()
        nested = SimpleNamespace(app=app, factory=factory)
        async def async_factory(): return make()
        def awaitable_factory(): return async_factory()
        def required_factory(argument): return make()
        def failing_factory(): raise RuntimeError('private-runtime-value')
        def generator_factory(): yield make()
        async def async_generator_factory(): yield make()
        class AsyncFactory:
            async def __call__(self): return make()
        async_instance = AsyncFactory()
        class OpaqueFactory:
            @property
            def __signature__(self): raise RuntimeError('private-runtime-value')
            def __call__(self): return make()
        opaque_factory = OpaqueFactory()
        """),
        encoding="utf-8",
    )
    (tmp_path / "eager.py").write_text(
        "raise RuntimeError('private-runtime-value')\n", encoding="utf-8"
    )
    (tmp_path / "factory_support.py").write_text(
        "VALUE = 'configured'\n", encoding="utf-8"
    )
    return tmp_path


@pytest.fixture
def local_export_app(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "schema_metadata.py").write_text(
        "DESCRIPTION = 'Local message metadata'\n", encoding="utf-8"
    )
    (project / "app.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from pydantic import BaseModel, ConfigDict
        from fastapi_canon.integrations.webrtc import DataChannelSpec, Session, WebRtcRouter

        def describe(schema):
            from schema_metadata import DESCRIPTION
            schema['description'] = DESCRIPTION

        class Message(BaseModel):
            model_config = ConfigDict(json_schema_extra=describe)
            text: str

        channel = DataChannelSpec('messages', receive_model=Message)
        rtc = WebRtcRouter()

        @rtc.session('/rtc', name='demo', data_channels=[channel])
        def session() -> Session:
            return Session()

        app = FastAPI()
        app.include_router(rtc)

        @app.get('/message')
        def message() -> Message:
            return Message(text='hello')
        """),
        encoding="utf-8",
    )
    return project


def test_installed_sse_cli_keeps_app_root_during_export(local_export_app: Path) -> None:
    schema = local_export_app / "schema.json"
    result = _run_installed_cli(
        local_export_app, "sse", "schema", "--app", "app:app", "--output", schema.name
    )
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads(schema.read_text(encoding="utf-8"))
    assert document["components"]["schemas"]["Message"]["description"] == (
        "Local message metadata"
    )
    client = ("--schema", schema.name, "--language", "python", "--output", "sdk")
    result = _run_installed_cli(local_export_app, "sse", "generate", *client)
    assert result.returncode == 0, result.stdout + result.stderr
    result = _run_installed_cli(
        local_export_app, "sse", "check", "--app", "app:app", *client
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_installed_sse_sync_uses_configuration_root(local_export_app: Path) -> None:
    config = local_export_app / "pyproject.toml"
    config.write_text(
        '[tool.fastapi-canon.sse]\napp = "app:app"\nschema = "schema.json"\n',
        encoding="utf-8",
    )
    working_directory = local_export_app.parent
    (working_directory / "app.py").write_text(
        "raise RuntimeError('Wrong application module')\n", encoding="utf-8"
    )
    result = _run_installed_cli(
        working_directory, "sse", "sync", "--config", str(config)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads(
        (local_export_app / "schema.json").read_text(encoding="utf-8")
    )
    assert document["components"]["schemas"]["Message"]["description"] == (
        "Local message metadata"
    )


def test_installed_webrtc_cli_keeps_app_root_during_export(
    local_export_app: Path,
) -> None:
    contract = local_export_app / "contract.json"
    result = _run_installed_cli(
        local_export_app,
        "webrtc",
        "contract",
        "--app",
        "app:app",
        "--output",
        contract.name,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads(contract.read_text(encoding="utf-8"))
    assert document["definitions"]["Message"]["description"] == "Local message metadata"
    result = _run_installed_cli(
        local_export_app, "webrtc", "generate", "--app", "app:app", "--output", "sdk"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (local_export_app / "sdk" / "index.ts").is_file()


def test_installed_sse_cli_accepts_importable_module_names(tmp_path: Path) -> None:
    (tmp_path / "my-app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI(title='Local app')\n",
        encoding="utf-8",
    )
    result = _run_installed_cli(
        tmp_path, "sse", "schema", "--app", "my-app:app", "--output", "schema.json"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads((tmp_path / "schema.json").read_text(encoding="utf-8"))
    assert document["info"]["title"] == "Local app"


@pytest.mark.parametrize(
    "kind", ["inspect", "check", "contracts", "generate", "sse", "webrtc"]
)
@pytest.mark.parametrize("attribute", ["nested.app", "nested.factory"])
def test_commands_load_instances_or_one_factory_without_runtime_execution(
    application_module: Path, kind: str, attribute: str
) -> None:
    result = _run(application_module, kind, f"targets:{attribute}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "private-runtime-value" not in result.stdout + result.stderr
    if kind == "inspect":
        report = json.loads(result.stdout)
        assert report["operations"][0]["operation_id"] == "demo.ping"
    elif kind == "check":
        assert json.loads(result.stdout)["complete"]
    elif kind == "contracts":
        document = json.loads(
            (application_module / "contracts/openapi.json").read_text()
        )
        assert document["paths"]["/ping"]["get"]["operationId"] == "demo.ping"
    elif kind in {"sse", "webrtc"}:
        document = json.loads((application_module / f"{kind}.json").read_text())
        assert ("paths" if kind == "sse" else "sessions") in document
    else:
        assert (application_module / "sdk/.fastapi-canon-sse.json").is_file()


@pytest.mark.parametrize("kind", ["sse", "webrtc"])
def test_transport_export_rejects_a_factory_with_required_arguments(
    application_module: Path, kind: str
) -> None:
    result = _run(application_module, kind, "targets:required_factory")
    assert result.returncode == 2
    assert "zero-argument" in result.stderr
    assert not (application_module / f"{kind}.json").exists()


# Every command must render both loader error types. The loader itself resolves
# the remaining target shapes before returning control to any command.
@pytest.mark.parametrize(
    ("kind", "reference", "hint"),
    [
        (kind, reference, hint)
        for kind in ("inspect", "check", "contracts", "generate")
        for reference, hint in (
            ("targets:failing_factory", "factory"),
            ("targets:awaitable_factory", "synchronous"),
        )
    ]
    + [
        ("inspect", "eager:app", "import"),
        ("inspect", "targets:nested.missing", "attribute"),
        ("inspect", "targets:required_factory", "zero-argument"),
        ("inspect", "targets:async_factory", "synchronous"),
        ("inspect", "targets:generator_factory", "generator"),
        ("inspect", "targets:async_generator_factory", "generator"),
        ("inspect", "targets:async_instance", "synchronous"),
        ("inspect", "targets:opaque_factory", "inspectable"),
    ],
)
def test_invalid_targets_have_actionable_sanitized_diagnostics(
    application_module: Path, kind: str, reference: str, hint: str
) -> None:
    result = _run(application_module, kind, reference)
    assert result.returncode == 2
    output = result.stdout + result.stderr
    assert hint in output.lower()
    assert reference in output
    assert "private-runtime-value" not in output
    assert "Traceback" not in output
    assert "was never awaited" not in output
    assert not (application_module / "contracts").exists()
    assert not (application_module / "sdk").exists()
    if kind in ("inspect", "check"):
        assert json.loads(result.stdout)["error"]


@pytest.mark.parametrize("kind", ["inspect", "check"])
def test_text_loading_errors_have_the_same_sanitized_hint(
    application_module: Path,
    kind: str,
) -> None:
    result = _run(application_module, kind, "eager:app", output_format="text")
    assert result.returncode == 2
    assert "Cannot import 'eager:app' (RuntimeError)" in result.stderr
    assert "runtime configuration" in result.stderr
    assert "private-runtime-value" not in result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_generation_keeps_config_root_available_for_factory_imports(
    application_module: Path,
) -> None:
    generated = _run(application_module, "generate", "targets:nested.factory")
    assert generated.returncode == 0, generated.stderr
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "generate",
            "--config",
            str(application_module / "fastapi-canon.toml"),
            "--check",
        ],
        cwd=application_module.parent,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _run_installed_cli(
    directory: Path, *arguments: str
) -> subprocess.CompletedProcess[str]:
    cli = Path(sys.executable).with_name(
        "fastapi-canon.exe" if os.name == "nt" else "fastapi-canon"
    )
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [str(cli), *arguments],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _run(
    directory: Path,
    kind: str,
    reference: str,
    *,
    output_format: str = "json",
) -> subprocess.CompletedProcess[str]:
    if kind == "inspect":
        arguments = ["inspect", reference, "--format", output_format]
    elif kind == "check":
        arguments = [
            "check",
            "composition",
            "targets:composition",
            "--app",
            reference,
            "--format",
            output_format,
        ]
    elif kind == "contracts":
        arguments = [
            "contracts",
            "export",
            "--app",
            reference,
            "--output-dir",
            "contracts",
        ]
    elif kind in {"sse", "webrtc"}:
        subcommand = "schema" if kind == "sse" else "contract"
        arguments = [kind, subcommand, "--app", reference, "--output", f"{kind}.json"]
    else:
        (directory / "fastapi-canon.toml").write_text(
            f'[codegen]\nversion = 2\napp = "{reference}"\n'
            '[codegen.targets.streams]\ngenerator = "sse"\n'
            'language = "python"\noutput = "sdk"\n',
            encoding="utf-8",
        )
        arguments = ["generate"]
    return subprocess.run(
        [sys.executable, "-m", "fastapi_canon", *arguments],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
