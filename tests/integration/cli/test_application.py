"""CLI targets share bounded loading, factory and diagnostic behavior."""

import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.cli import main

_TARGETS = ["nested.app", "nested.factory", "composition"]
_LOADING_COMMANDS = [
    pytest.param(arguments, id=" ".join(arguments[:2]))
    for arguments in (
        ["check", "composition", "--app", "upgraded:app"],
        ["inspect", "--app", "upgraded:app"],
        ["generate", "--config", "fastapi-canon.toml"],
        ["settings", "check", "upgraded:app"],
        ["settings", "export", "upgraded:app"],
        ["serve", "--app", "upgraded:app"],
    )
]


@pytest.fixture
def application_module(tmp_path: Path) -> Path:
    (tmp_path / "targets.py").write_text(
        dedent("""
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from fastapi import Depends, FastAPI
        from fastapi_canon import Router, Application, Feature

        calls = 0
        @asynccontextmanager
        async def lifespan(app):
            raise RuntimeError('private-runtime-value')
            yield
        def runtime_dependency():
            raise RuntimeError('private-runtime-value')
        router = Router(namespace='demo')
        @router.get('/ping', dependencies=[Depends(runtime_dependency)])
        def ping() -> str: return 'pong'
        composition = Application(features=[Feature(name='demo', routers=[router])])
        class CustomFastAPI(FastAPI):
            async def __call__(self, scope, receive, send):
                raise AssertionError('Do not call an app instance')
        def make():
            return composition.build(CustomFastAPI(lifespan=lifespan))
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

        def describe(schema):
            from schema_metadata import DESCRIPTION
            schema['description'] = DESCRIPTION

        class Message(BaseModel):
            model_config = ConfigDict(json_schema_extra=describe)
            text: str

        app = FastAPI()

        @app.get('/message')
        def message() -> Message:
            return Message(text='hello')
        """),
        encoding="utf-8",
    )
    return project


def test_installed_export_keeps_app_root_available(local_export_app: Path) -> None:
    result = _run_installed_cli(
        local_export_app,
        "contracts",
        "export",
        "--app",
        "app:app",
        "--output-dir",
        "contracts",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _message_description(local_export_app) == "Local message metadata"


def test_installed_generate_uses_configuration_root(local_export_app: Path) -> None:
    config = local_export_app / "pyproject.toml"
    config.write_text(
        '[tool.fastapi-canon.codegen]\nversion = 2\napp = "app:app"\n'
        '[tool.fastapi-canon.codegen.targets.streams]\ntransports = ["sse"]\n'
        'language = "python"\noutput = "sdk"\n',
        encoding="utf-8",
    )
    working_directory = local_export_app.parent
    (working_directory / "app.py").write_text(
        "raise RuntimeError('Wrong application module')\n", encoding="utf-8"
    )
    command = ("generate", "--config", str(config))
    written = _run_installed_cli(working_directory, *command)
    assert written.returncode == 0, written.stdout + written.stderr
    checked = _run_installed_cli(working_directory, *command, "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert _message_description(local_export_app) == "Local message metadata"


def test_installed_export_accepts_importable_module_names(tmp_path: Path) -> None:
    (tmp_path / "my-app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI(title='Local app')\n",
        encoding="utf-8",
    )
    result = _run_installed_cli(
        tmp_path, "contracts", "export", "--app", "my-app:app", "--output-dir", "out"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    document = json.loads((tmp_path / "out/openapi.json").read_text(encoding="utf-8"))
    assert document["info"]["title"] == "Local app"


@pytest.mark.parametrize(
    "arguments",
    [
        ("inspect",),
        ("check", "composition"),
        ("contracts", "export", "--output-dir", "saved"),
        ("generate",),
    ],
    ids=["inspect", "check", "export", "generate"],
)
def test_app_setting_is_shared_and_can_be_overridden(
    application_module: Path, arguments: tuple[str, ...]
) -> None:
    config = application_module / "fastapi-canon.toml"
    content = (
        'app = "targets:nested.factory"\n'
        '[codegen]\nversion = 2\napp = "missing_codegen:app"\n'
        '[codegen.targets.web]\nlanguage = "typescript"\n'
        'generator = "app-sdk"\noutput = "sdk"\n'
    )
    config.write_text(content, encoding="utf-8")
    run = _run_installed_cli(application_module, *arguments)
    assert run.returncode == 0, run.stderr
    config.write_text(
        content.replace("targets:nested.factory", "missing:app"), encoding="utf-8"
    )
    override = _run_installed_cli(
        application_module.parent,
        *arguments,
        "--config",
        str(config),
        "--app",
        "targets:nested.factory",
    )
    assert override.returncode == 0, override.stderr


def _message_description(root: Path) -> str:
    document = json.loads((root / "contracts/openapi.json").read_text("utf-8"))
    return document["components"]["schemas"]["Message"]["description"]


def _run_loaded_target(
    directory: Path, kind: str, attribute: str
) -> subprocess.CompletedProcess[str]:
    result = _run(directory, kind, f"targets:{attribute}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "private-runtime-value" not in result.stdout + result.stderr
    return result


@pytest.mark.parametrize("attribute", _TARGETS)
def test_inspect_loads_instances_or_one_factory_without_runtime_execution(
    application_module: Path, attribute: str
) -> None:
    result = _run_loaded_target(application_module, "inspect", attribute)
    report = json.loads(result.stdout)
    assert report["operations"][0]["operation_id"] == "demo.ping"


@pytest.mark.parametrize("attribute", _TARGETS)
def test_check_loads_instances_or_one_factory_without_runtime_execution(
    application_module: Path, attribute: str
) -> None:
    result = _run_loaded_target(application_module, "check", attribute)
    assert json.loads(result.stdout)["applications"][0]["report"]["complete"]


@pytest.mark.parametrize("attribute", _TARGETS)
def test_contracts_load_instances_or_one_factory_without_runtime_execution(
    application_module: Path, attribute: str
) -> None:
    _run_loaded_target(application_module, "contracts", attribute)
    document = json.loads((application_module / "contracts/openapi.json").read_text())
    assert document["paths"]["/ping"]["get"]["operationId"] == "demo.ping"


@pytest.mark.parametrize("attribute", _TARGETS)
def test_generate_loads_instances_or_one_factory_without_runtime_execution(
    application_module: Path, attribute: str
) -> None:
    _run_loaded_target(application_module, "generate", attribute)
    assert (application_module / "sdk/api_client/.canon-app-sdk.json").is_file()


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
        ("contracts", "targets:required_factory", "zero-argument"),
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
    if kind == "inspect":
        assert json.loads(result.stdout)["error"]
    if kind == "check":
        assert json.loads(result.stdout)["applications"][0]["report"]["error"]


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
        arguments = ["inspect", "--app", reference, "--format", output_format]
    elif kind == "check":
        arguments = [
            "check",
            "composition",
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
    else:
        (directory / "fastapi-canon.toml").write_text(
            f'[codegen]\nversion = 2\napp = "{reference}"\n'
            '[codegen.targets.streams]\ntransports = ["sse"]\n'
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


def test_import_failure_identifies_application_code_without_echoing_secrets(
    application_module: Path,
) -> None:
    (application_module / "broken.py").write_text(
        "def make():\n    raise TypeError('private-runtime-value')\napp = make()\n",
        encoding="utf-8",
    )
    result = _run(application_module, "inspect", "broken:app", output_format="json")
    assert result.returncode == 2
    message = json.loads(result.stdout)["error"]
    assert "TypeError" in message and "broken.py:2" in message
    assert "module path" not in message
    assert "private-runtime-value" not in result.stdout + result.stderr


def test_invalid_settings_name_their_fields_without_values(
    application_module: Path,
) -> None:
    (application_module / "configured.py").write_text(
        dedent(
            """
            from pydantic import BaseModel, Field, field_validator


            class Backend(BaseModel):
                token: str = Field(min_length=32)
                port: int = 8000
                name: str = "api"

                @field_validator("name")
                @classmethod
                def reject(cls, value: str) -> str:
                    raise ValueError(f"private-runtime-value {value}")


            settings = Backend(token="private-runtime-value", port="many", name="api")
            """
        ),
        encoding="utf-8",
    )
    result = _run(application_module, "inspect", "configured:app", output_format="text")
    assert result.returncode == 2
    assert "Backend.token: string_too_short" in result.stderr
    assert "Backend.port: int_parsing" in result.stderr
    assert "Backend.name: value_error" in result.stderr
    assert "private-runtime-value" not in result.stdout + result.stderr


def test_import_errors_name_the_missing_name_and_the_importing_file(
    application_module: Path,
) -> None:
    settings = application_module / "backend/features/settings.py"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        "import json\nfrom json import missing_name\n", encoding="utf-8"
    )
    (application_module / "eager.py").write_text(
        "import backend.features.settings\n", encoding="utf-8"
    )
    result = _run(application_module, "inspect", "eager:app", output_format="text")
    assert result.returncode == 2
    assert result.stderr == (
        "Cannot import 'eager:app': cannot import name 'missing_name' from 'json'\n"
        "  at backend/features/settings.py:2\n"
    )


def test_a_missing_dependency_is_not_reported_as_a_wrong_target(
    application_module: Path,
) -> None:
    (application_module / "eager.py").write_text(
        "import missing_dependency\n", encoding="utf-8"
    )
    result = _run(application_module, "inspect", "eager:app", output_format="text")
    assert result.returncode == 2
    assert result.stderr == (
        "Cannot import 'eager:app': No module named 'missing_dependency'\n"
        "  at eager.py:1\n"
    )


@pytest.mark.parametrize("target", ["app", "make"])
def test_canon_findings_survive_import_and_factory_failures(
    application_module: Path, target: str
) -> None:
    (application_module / "broken.py").write_text(
        dedent("""
        from fastapi import FastAPI
        from fastapi_canon import Application, Feature, Router

        router = Router(namespace="tasks")

        @router.mcp.tool()
        def read() -> str: return ""

        def make():
            feature = Feature(name="tasks", routers=[router])
            return Application(features=[feature]).build(FastAPI())
        """),
        encoding="utf-8",
    )
    (application_module / "broken_app.py").write_text(
        "from broken import make\napp = make()\n", encoding="utf-8"
    )
    module = "broken_app" if target == "app" else "broken"
    result = _run(
        application_module, "inspect", f"{module}:{target}", output_format="text"
    )
    assert result.returncode == 2
    assert "canon.integrations.E001: Feature 'tasks'" in result.stderr
    assert "Hint: Add Mcp() to integrations." in result.stderr
    assert result.stderr.endswith("  at broken.py:12\n")
    assert "lifespan" not in result.stderr


@pytest.mark.parametrize(
    ("body", "cause"),
    [
        pytest.param(
            "import missing_dependency",
            "No module named 'missing_dependency'\n  at lazy.py:3\n",
            id="missing-dependency",
        ),
        pytest.param(
            "from fastapi_canon import Service; Service(name='')",
            "service.name must be a non-empty string\n  at lazy.py:3\n",
            id="canon-configuration",
        ),
    ],
)
def test_lazy_attributes_keep_the_cause_of_a_load_failure(
    application_module: Path, body: str, cause: str
) -> None:
    (application_module / "lazy.py").write_text(
        f"def __getattr__(name):\n    if name == 'app':\n        {body}\n"
        "    raise AttributeError(name)\n",
        encoding="utf-8",
    )
    result = _run(application_module, "inspect", "lazy:app", output_format="text")
    assert result.returncode == 2
    assert result.stderr == f"Cannot resolve attribute in 'lazy:app': {cause}"
    missing = _run(application_module, "inspect", "lazy:other", output_format="text")
    assert "(AttributeError); check each dotted attribute" in missing.stderr


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        pytest.param(
            "ImportError('private-runtime-value')", "(ImportError)", id="bare"
        ),
        pytest.param(
            "ImportError('private-runtime-value', name='native')",
            "cannot import module 'native'",
            id="named-module",
        ),
        pytest.param(
            "ModuleNotFoundError('private-runtime-value', name='eager')",
            "No module named 'eager'",
            id="named-target",
        ),
    ],
)
def test_import_errors_never_print_application_text(
    application_module: Path, error: str, shown: str
) -> None:
    (application_module / "eager.py").write_text(f"raise {error}\n", encoding="utf-8")
    result = _run(application_module, "inspect", "eager:app", output_format="text")
    assert result.returncode == 2
    assert shown in result.stderr
    assert "private-runtime-value" not in result.stdout + result.stderr


def test_circular_imports_are_still_named(application_module: Path) -> None:
    package = application_module / "backend"
    package.mkdir()
    (package / "app.py").write_text(
        "from backend.other import value\napp = value\n", encoding="utf-8"
    )
    (package / "other.py").write_text(
        "from backend.app import app\nvalue = app\n", encoding="utf-8"
    )
    result = _run(
        application_module, "inspect", "backend.app:app", output_format="text"
    )
    assert result.returncode == 2
    assert result.stderr == (
        "Cannot import 'backend.app:app': cannot import name 'app' from 'backend.app' "
        "(most likely due to a circular import)\n"
        "  at backend/other.py:1\n"
    )


def test_a_missing_canon_extra_keeps_its_installation_hint(
    application_module: Path,
) -> None:
    (application_module / "eager.py").write_text(
        "import sys\nsys.modules['pydantic_settings'] = None\n"
        "from fastapi_canon.integrations.settings import Settings\n",
        encoding="utf-8",
    )
    result = _run(application_module, "inspect", "eager:app", output_format="text")
    assert result.returncode == 2
    assert result.stderr == (
        "Cannot import 'eager:app': Install fastapi-canon[settings] to use Settings\n"
        "  at eager.py:3\n"
    )


def test_library_failures_name_the_application_frame(
    application_module: Path,
) -> None:
    (application_module / "eager.py").write_text(
        "from pydantic import TypeAdapter\n"
        "TypeAdapter(int).validate_python('private-runtime-value')\n",
        encoding="utf-8",
    )
    result = _run(application_module, "inspect", "eager:app", output_format="text")
    assert result.returncode == 2
    assert "(ValidationError)\n  at eager.py:2\n" in result.stderr
    assert "lifespan" in result.stderr
    assert "private-runtime-value" not in result.stderr


def test_syntax_errors_name_the_file_without_configuration_advice(
    application_module: Path,
) -> None:
    (application_module / "invalid.py").write_text("x = (\n", encoding="utf-8")
    (application_module / "eager.py").write_text("import invalid\n", encoding="utf-8")
    result = _run(application_module, "inspect", "eager:app", output_format="text")
    assert result.returncode == 2
    assert "(SyntaxError)\n  at invalid.py:1\n" in result.stderr
    assert "lifespan" not in result.stderr


def test_a_missing_module_still_reports_the_target_path(
    application_module: Path,
) -> None:
    result = _run(
        application_module, "inspect", "missing_module:app", output_format="text"
    )
    assert result.returncode == 2
    assert "module path" in result.stderr
    assert "missing_module:app" in result.stderr


def _load_upgraded(
    directory: Path, source: str, arguments: list[str], monkeypatch: pytest.MonkeyPatch
) -> int:
    (directory / "upgraded.py").write_text(source, encoding="utf-8")
    (directory / "fastapi-canon.toml").write_text(
        '[codegen]\nversion = 2\napp = "upgraded:app"\n'
        '[codegen.targets.streams]\ntransports = ["sse"]\n'
        'language = "python"\noutput = "sdk"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(directory)
    return main(arguments)


@pytest.mark.parametrize("arguments", _LOADING_COMMANDS)
@pytest.mark.parametrize(
    ("source", "repair"),
    [
        pytest.param(
            "from fastapi_canon import Application\n"
            "app = Application('private-runtime-value', features=[])\n",
            "Cannot import 'upgraded:app': Application takes only keyword arguments. "
            "Use name=, version= and environment=.\n  at upgraded.py:2\n",
            id="positional-service",
        ),
        pytest.param(
            "from fastapi_canon import Application\n"
            "app = Application(\n    features=[],\n"
            "    service='private-runtime-value',\n)\n",
            "Cannot import 'upgraded:app': Application no longer takes service=. "
            "Use name=, version= and environment=.\n  at upgraded.py:2\n",
            id="service-keyword",
        ),
        pytest.param(
            "from fastapi_canon.integrations.settings import Settings\n"
            "class AppSettings(Settings, env_prefix='private-runtime-value'): ...\n",
            "Cannot import 'upgraded:app': AppSettings: set model_config = "
            "SettingsConfigDict(env_prefix=...) in the class body instead of class "
            "keywords\n  at upgraded.py:2\n",
            id="settings-keyword",
        ),
    ],
)
def test_every_command_names_the_replacement_of_a_removed_declaration(
    tmp_path: Path,
    arguments: list[str],
    source: str,
    repair: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _load_upgraded(tmp_path, source, arguments, monkeypatch) == 2
    output = "".join(capsys.readouterr())
    assert repair in output
    assert "private-runtime-value" not in output


@pytest.mark.parametrize("arguments", _LOADING_COMMANDS)
@pytest.mark.parametrize(
    "error", ["TypeError", "FeatureConfigurationError", "ConfigurationError"]
)
def test_every_command_hides_messages_raised_by_the_application(
    tmp_path: Path,
    arguments: list[str],
    error: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = (
        "from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError\n"
        f"raise {error}('Application no longer takes private-runtime-value')\n"
    )
    assert _load_upgraded(tmp_path, source, arguments, monkeypatch) == 2
    output = "".join(capsys.readouterr())
    assert f"Cannot import 'upgraded:app' ({error})\n  at upgraded.py:2\n" in output
    assert "The message is hidden" in output
    assert "private-runtime-value" not in output
