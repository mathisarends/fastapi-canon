import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CONFIGS = (
    "--config",
    "kernel/fastapi-canon.toml",
    "--config",
    "browser/fastapi-canon.toml",
)


@pytest.fixture
def repository(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    _service(
        tmp_path / "kernel",
        target="browser",
        resource="checkpoints",
        package=getattr(request, "param", "browser_client.checkpoints"),
        client="CheckpointsClient",
    )
    _service(
        tmp_path / "browser",
        target="python",
        resource="pages",
        package="browser_client",
        client="BrowserClient",
    )
    generated = _generate(tmp_path, *_CONFIGS)
    assert generated.returncode == 0, generated.stdout + generated.stderr
    return tmp_path


@pytest.mark.parametrize(
    ("repository", "package"),
    [
        pytest.param(
            "browser_client.checkpoints", "browser_client.checkpoints", id="nested"
        ),
        pytest.param("kernel_client", "kernel_client", id="sibling"),
    ],
    indirect=["repository"],
)
def test_two_services_share_one_python_output(repository: Path, package: str) -> None:
    checked = _generate(repository, "--check", *_CONFIGS)

    assert checked.returncode == 0, checked.stdout + checked.stderr
    report = json.loads(checked.stdout)
    assert report["schema_version"] == 2
    assert [item["config"] for item in report["configurations"]] == [
        "kernel/fastapi-canon.toml",
        "browser/fastapi-canon.toml",
    ]
    assert {
        step["status"]
        for item in report["configurations"]
        for step in item["report"]["steps"]
    } == {"current"}
    imported = subprocess.run(
        [
            sys.executable,
            "-c",
            "from browser_client import BrowserClient\n"
            f"from {package} import CheckpointsClient\n"
            "print(BrowserClient.__module__, CheckpointsClient.__module__)",
        ],
        cwd=repository / "generated",
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert imported.stdout.split() == [
        "browser_client.client",
        f"{package}.client",
    ], imported.stderr


def test_drift_in_one_service_decides_the_exit_code(repository: Path) -> None:
    client = repository / "generated/browser_client/checkpoints/client.py"
    client.write_text("drift\n", encoding="utf-8")

    checked = _generate(repository, "--check", *_CONFIGS)

    assert checked.returncode == 1, checked.stdout + checked.stderr
    kernel, browser = json.loads(checked.stdout)["configurations"]
    assert (kernel["report"]["status"], browser["report"]["status"]) == (
        "drift",
        "success",
    )
    assert client.read_text(encoding="utf-8") == "drift\n"


def test_text_report_names_each_configuration(repository: Path) -> None:
    checked = _generate(repository, "--check", *_CONFIGS, output="text")

    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert checked.stdout.splitlines() == [
        "== kernel/fastapi-canon.toml",
        "contracts: current",
        "browser: current",
        "== browser/fastapi-canon.toml",
        "contracts: current",
        "python: current",
    ]


def test_target_selection_needs_a_single_configuration(repository: Path) -> None:
    selected = _generate(repository, "--check", "--target", "python", *_CONFIGS)

    assert selected.returncode == 2
    assert json.loads(selected.stdout)["error"] == "--target needs a single --config"


def _service(
    root: Path, *, target: str, resource: str, package: str, client: str
) -> None:
    root.mkdir()
    (root / "service.py").write_text(
        "from fastapi import FastAPI\n"
        "from fastapi_canon import Composition, Feature, Router, public\n"
        f"router = Router(requires=public, tags=['{resource}'])\n"
        f"@router.get('/{resource}/{{item_id}}', operation_id='{resource}.get')\n"
        "async def get(item_id: int) -> int:\n"
        "    return item_id\n"
        f"feature = Feature(name='{resource}', routers=[router])\n"
        "app = Composition(features=[feature]).build(FastAPI())\n",
        encoding="utf-8",
    )
    (root / "fastapi-canon.toml").write_text(
        "[codegen]\n"
        "version = 2\n"
        'app = "service:app"\n'
        f"[codegen.targets.{target}]\n"
        'generator = "app-sdk"\n'
        'language = "python"\n'
        'output = "../generated"\n'
        f'package = "{package}"\n'
        f'client-name = "{client}"\n',
        encoding="utf-8",
    )


def _generate(
    root: Path, *arguments: str, output: str = "json"
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "generate",
            "--format",
            output,
            *arguments,
        ],
        cwd=root,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
