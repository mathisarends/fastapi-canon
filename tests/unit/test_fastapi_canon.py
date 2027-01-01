import subprocess
import sys
from importlib.metadata import metadata
from pathlib import Path

import pytest

import fastapi_canon
from fastapi_canon import websockets

APPLICATION_NAMES = {
    "ApiKeyHeader",
    "Background",
    "Bearer",
    "BinaryBody",
    "CanonResponse",
    "Application",
    "CookieAuth",
    "Error",
    "ErrorOptions",
    "Event",
    "Feature",
    "Gate",
    "Inject",
    "Lease",
    "Lost",
    "ResponseHeaders",
    "Resumable",
    "Resume",
    "Router",
    "Scoped",
    "Service",
    "Shutdown",
    "WebSocket",
    "Worker",
    "__version__",
    "authenticated",
    "check_app",
    "export_contracts",
    "gate",
    "permission",
    "public",
    "inspect_app",
    "ref",
}


def test_package_declares_mit_license() -> None:
    package = metadata("fastapi-canon")

    assert package["License-Expression"] == "MIT"
    assert "License :: OSI Approved :: MIT License" in package.get_all("Classifier", [])


def test_root_exports_only_application_building_names() -> None:
    assert set(fastapi_canon.__all__) == APPLICATION_NAMES
    assert set(dir(fastapi_canon)) >= APPLICATION_NAMES
    assert all(hasattr(fastapi_canon, name) for name in APPLICATION_NAMES)
    assert not hasattr(fastapi_canon, "APIRouter")
    assert not hasattr(fastapi_canon, "ServiceScope")
    assert "WebSocket" not in dir(websockets)


def test_canon_response_can_be_the_first_canon_import() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "from fastapi_canon import CanonResponse\n"
            "assert CanonResponse.empty().status == 204",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_source_check_runs_without_importing_the_application_stack(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text(
        "from fastapi_canon import Feature\n", encoding="utf-8"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys\n"
            "from fastapi_canon.cli import main\n"
            "assert main(['check', 'errors', sys.argv[1]]) == 0\n"
            "assert not {'fastapi', 'pydantic', 'dishka'} & sys.modules.keys()",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_default_lifespan_does_not_load_logging_processors() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import asyncio, sys\n"
            "from fastapi import FastAPI\n"
            "from fastapi_canon import Application\n"
            "async def start():\n"
            "    app = Application().build(FastAPI())\n"
            "    async with app.router.lifespan_context(app):\n"
            "        assert 'structlog' not in sys.modules\n"
            "asyncio.run(start())",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "name",
    [
        "Workers",
        "WebSocketChannel",
        "APIRouteKwargs",
        "IncludeRouterKwargs",
        "RouteKwargs",
        "RouterKwargs",
        "SocketRouteKwargs",
        "StreamRouteKwargs",
        "WebSocketKwargs",
        "WebSocketPolicy",
        "Socket",
        "ChannelOptions",
        "Database",
        "ErrorRegistry",
        "CanonRouter",
        "HTTPMethod",
        "CheckReport",
    ],
)
def test_root_does_not_resolve_moved_names(name: str) -> None:
    assert not hasattr(fastapi_canon, name)
