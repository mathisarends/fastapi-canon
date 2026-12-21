"""The core package must work even when the optional dependency is absent."""

import subprocess
import sys
import textwrap


def test_core_runtime_and_cli_help_work_without_optional_tools() -> None:
    script = textwrap.dedent("""\
        import sys
        from importlib.abc import MetaPathFinder

        class NoOptionalTools(MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if any(fullname == name or fullname.startswith(name + ".")
                       for name in ("jinja2", "jsonschema", "opentelemetry", "sqlalchemy", "fastmcp", "mcp")):
                    raise ModuleNotFoundError("Extension deliberately unavailable", name=fullname)

        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        sys.meta_path.insert(0, NoOptionalTools())
        from fastapi_canon import APIRouter, Composition, Feature
        from http import HTTPMethod
        from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations

        router = APIRouter()
        @router.api_route("/health", methods=[HTTPMethod.GET])
        async def health() -> dict[str, str]:
            return {"status": "ok"}

        feature = Feature(name="health", routers=[router], integrations=FeatureIntegrations())
        app = Composition(features=[feature], integrations=AppIntegrations()).build(FastAPI())
        with TestClient(app) as client:
            assert client.get("/health").json() == {"status": "ok"}
        assert "/health" in app.openapi()["paths"]
        assert not any(name.startswith("fastapi_canon.sse") for name in sys.modules)
        from fastapi_canon import WebSocket
        from fastapi_canon.websockets import Socket
        from fastapi_canon.cli import main
        for args in (["--help"], ["sse", "--help"], ["websockets", "--help"]):
            try:
                main(args)
            except SystemExit as result:
                assert result.code == 0
    """)
    result = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
