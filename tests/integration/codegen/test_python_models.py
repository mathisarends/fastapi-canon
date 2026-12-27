import asyncio
import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

import httpx2
import pytest

from fastapi_canon.codegen import TargetConfig, load_generator
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.errors import ConfigurationError
from tests.fixtures.app_sdk_defaults import app
from tests.fixtures.server import serve

MODELS = ["Settings", "SettingsEvent", "SocketSettings"]


@pytest.fixture(scope="module", params=["ignore", "keep"])
def policy(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def sdk(tmp_path_factory: pytest.TempPathFactory, policy: str) -> ModuleType:
    root = tmp_path_factory.mktemp(policy)
    package = f"settings_{policy}"
    generate(load_config(_config(root, policy, f'package = "{package}"')))
    sys.path.insert(0, str(root / "clients"))
    try:
        return importlib.import_module(package)
    finally:
        sys.path.pop(0)


@pytest.mark.parametrize("name", MODELS)
def test_omitted_fields_take_their_contract_default(sdk: ModuleType, name: str) -> None:
    settings = getattr(sdk.settings, name).model_validate({"title": "a"})
    assert settings.model_dump(mode="json", by_alias=True) == {
        "title": "a",
        "retries": 3,
        "note": "empty",
        "parent": None,
        "density": "comfortable",
        "densities": ["compact", None],
        "theme": {"name": "dark", "scale": 1.0},
        "themes": [{"name": "light", "scale": 1.0}],
        "labels": {"team": "core"},
        "tagList": [],
        "owner": str(UUID(int=1)),
    }
    assert settings.density is sdk.settings.Density.COMFORTABLE
    assert settings.densities[0] is sdk.settings.Density.COMPACT
    assert isinstance(settings.theme, sdk.settings.Theme)
    assert isinstance(settings.themes[0], sdk.settings.Theme)
    assert settings.owner == UUID(int=1)
    assert settings.model_fields_set == {"title"}


@pytest.mark.parametrize("name", MODELS)
def test_defaults_are_not_shared_between_models(sdk: ModuleType, name: str) -> None:
    changed, untouched = (getattr(sdk.settings, name)(title=title) for title in "ab")
    changed.labels["team"] = "web"
    changed.themes.clear()
    changed.theme.name = "blue"
    assert untouched.labels == {"team": "core"}
    assert len(untouched.themes) == 1
    assert untouched.theme.name == "dark"


async def test_requests_send_only_the_fields_the_caller_set(sdk: ModuleType) -> None:
    async with (
        asyncio.timeout(15),
        serve(app) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        saved = await api.settings.save(
            body=sdk.settings.Settings(title="a", retries=3)
        )
        assert saved.model_fields_set == {"title", "retries"}
        assert saved.density is sdk.settings.Density.COMFORTABLE
        received = await api.settings.received(
            settings=sdk.settings.SocketSettings(title="a", parent=None),
            sealed=sdk.settings.SocketSealed(),
        )
        assert received == {
            "settings": ["parent", "title"],
            "sealed": [],
            "limit": ["5"],
        }
        assert (await api.settings.read()).title == "socket"
        assert [event.title async for event in api.settings.events()] == ["event"]


@pytest.mark.parametrize("tag", [{}, {"type": "ping"}], ids=["omitted", "passed"])
async def test_every_transport_sends_a_tag_with_a_default(
    sdk: ModuleType, tag: dict[str, str]
) -> None:
    envelope = sdk.settings.Envelope(message=sdk.settings.Ping(value=3, **tag))
    async with (
        asyncio.timeout(15),
        serve(app) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        assert await api.settings.echo(body=envelope) == ["type", "value"]
        replayed = [fields async for fields in api.settings.replay(body=envelope)]
        assert replayed == [["type", "value"]]
        ping = sdk.settings.SocketPing(value=3, **tag)
        assert await api.settings.notify(message=ping) == ["type", "value"]


@pytest.mark.parametrize("name", ["Ping", "SocketPing"])
def test_only_the_tag_is_sent_without_being_set(sdk: ModuleType, name: str) -> None:
    ping = getattr(sdk.settings, name)()
    assert ping.model_dump(mode="json", exclude_unset=True) == {"type": "ping"}
    assert ping.value == 1


@pytest.mark.parametrize("name", MODELS)
def test_undeclared_fields_survive_only_when_kept(
    sdk: ModuleType, policy: str, name: str
) -> None:
    received = {"title": "a", "future": {"n": [1]}, "theme": {"name": "x", "hue": 7}}
    model = getattr(sdk.settings, name).model_validate(received)
    declared = {"title": "a", "theme": {"name": "x"}}
    expected = received if policy == "keep" else declared
    assert model.model_dump(exclude_unset=True) == expected


@pytest.mark.parametrize("name", ["Sealed", "SocketSealed"])
def test_closed_models_reject_undeclared_fields(sdk: ModuleType, name: str) -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        getattr(sdk.settings, name).model_validate({"future": 1})


async def test_a_loaded_resource_is_sent_back_with_its_undeclared_fields(
    sdk: ModuleType, policy: str
) -> None:
    resource = {"title": "a", "future": 1}
    sent: list[dict[str, Any]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=resource)

    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as http,
        sdk.Service("http://test", http_client=http) as api,
    ):
        loaded = await api.settings.save(body=sdk.settings.Settings(title="a"))
        await api.settings.save(body=loaded)
    assert sent[1] == (resource if policy == "keep" else {"title": "a"})


def test_type_checkers_see_defaulted_fields_as_present(
    sdk: ModuleType, tmp_path: Path
) -> None:
    package = Path(str(sdk.__file__)).parent
    fields = {
        "retries": "int",
        "note": "str | None",
        "density": "sdk.settings.Density",
        "theme": "sdk.settings.Theme",
        "themes": "list[sdk.settings.Theme]",
        "owner": "UUID",
    }
    checks = "\n".join(
        f"    assert_type(sdk.settings.{name}(title='a').{field}, {annotation})"
        for name in MODELS
        for field, annotation in fields.items()
    )
    consumer = tmp_path / "consumer.py"
    consumer.write_text(
        "from typing import assert_type\nfrom uuid import UUID\n"
        f"import {package.name} as sdk\n\ndef use() -> None:\n{checks}\n",
        encoding="utf-8",
    )
    options = ["--python", sys.executable, "--extra-search-path", str(package.parent)]
    checked = subprocess.run(
        [sys.executable, "-m", "ty", "check", *options, str(consumer)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_a_default_outside_its_enum_names_the_field(tmp_path: Path) -> None:
    config = load_config(_config(tmp_path, "ignore"))
    generate(config)
    path = tmp_path / "contracts/openapi.json"
    document = json.loads(path.read_bytes())
    fields = document["components"]["schemas"]["Settings"]["properties"]
    fields["density"]["default"] = "wide"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ConfigurationError, match=r"'wide' of Settings\.density"):
        generate(config, offline=True)


@pytest.mark.parametrize(
    ("language", "value", "message"),
    [
        ("typescript", "keep", "does not accept unknown-fields for typescript"),
        ("python", "drop", "unknown-fields must be ignore or keep"),
    ],
)
def test_invalid_unknown_fields_settings_are_rejected(
    tmp_path: Path, language: str, value: str, message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        load_config(_config(tmp_path, value, language=language))


def test_a_typescript_target_config_rejects_unknown_fields(tmp_path: Path) -> None:
    target = TargetConfig(name="web", output=tmp_path, unknown_fields="keep")
    with pytest.raises(ConfigurationError, match="does not accept unknown_fields"):
        load_generator("app-sdk").render(target, app.openapi(), tmp_path)


def _config(
    root: Path, policy: str, settings: str = "", *, language: str = "python"
) -> Path:
    config = root / "fastapi-canon.toml"
    config.write_text(
        f'''[codegen]
version = 2
app = "tests.fixtures.app_sdk_defaults:app"

[codegen.targets.sdk]
language = "{language}"
output = "clients"
client-name = "Service"
unknown-fields = "{policy}"
{settings}
''',
        encoding="utf-8",
    )
    return config
