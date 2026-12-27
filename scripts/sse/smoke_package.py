import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from enum import StrEnum
from importlib.metadata import version
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

import fastapi_canon.sse


class SmokeEventType(StrEnum):
    EVENT = "event"


class Event(BaseModel):
    type: Literal[SmokeEventType.EVENT] = SmokeEventType.EVENT
    text: str


def _main() -> None:  # noqa: PLR0915 -- runs its steps in order
    parser = argparse.ArgumentParser()
    parser.add_argument("--core-only", action="store_true")
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--http-client", choices=["httpx", "httpx2"], default="httpx")
    args = parser.parse_args()
    assert "site-packages" in str(Path(fastapi_canon.sse.__file__).resolve())
    assert (
        version("fastapi-canon") == fastapi_canon.__version__ == args.expected_version
    )
    router = APIRouter()

    @router.get("/events", response_class=EventSourceResponse, operation_id="events")
    async def events() -> AsyncIterator[Event]:
        yield Event(text="packaged")

    app = FastAPI()
    app.include_router(router)
    assert "/events" in app.openapi()["paths"]
    interpreter = Path(sys.executable)
    cli = interpreter.with_name(
        "fastapi-canon.exe" if os.name == "nt" else "fastapi-canon"
    )
    assert cli.is_file(), f"Missing installed console script: {cli}"
    with tempfile.TemporaryDirectory() as directory:
        working = Path(directory)
        (working / "app.py").write_text(
            "from collections.abc import AsyncIterator\n"
            "from typing import Annotated, Literal\n"
            "from fastapi import APIRouter, FastAPI, Path, Query\n"
            "from fastapi.sse import EventSourceResponse\n"
            "from pydantic import BaseModel, Field\n"
            "class Event(BaseModel):\n"
            '    type: Literal["event"]\n'
            "    text: str = Field(min_length=2, max_length=20, pattern='^[a-z]+$')\n"
            "class Done(BaseModel):\n"
            '    type: Literal["done"]\n'
            "    count: int = Field(ge=0)\n"
            "type Payload = Annotated[Event | Done, Field(discriminator='type')]\n"
            "router = APIRouter()\n"
            '@router.get("/events/{run_id}", operation_id="events", '
            "response_class=EventSourceResponse)\n"
            "async def events(run_id: Annotated[str, Path(pattern='^run_[a-z]+$')], "
            "limit: Annotated[int, Query(ge=1)] = 1) -> AsyncIterator[Payload]:\n"
            '    yield Event(type="event", text="packaged")\n'
            "class Request(BaseModel):\n"
            "    prompt: str = Field(min_length=2)\n"
            '@router.post("/events", operation_id="create_events", '
            "response_class=EventSourceResponse)\n"
            "async def create_events(body: Request) -> AsyncIterator[Payload]:\n"
            '    yield Event(type="event", text="packaged")\n'
            "app = FastAPI()\n"
            "app.include_router(router)\n",
            encoding="utf-8",
        )

        def run(*arguments, expected=0):
            result = subprocess.run(
                [str(cli), "generate", *arguments],
                cwd=working,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert result.returncode == expected, result.stdout + result.stderr
            return result

        (working / "fastapi-canon.toml").write_text(
            '[codegen]\nversion = 2\napp = "app:app"\n'
            '[codegen.targets.typescript]\ntransports = ["sse"]\n'
            'output = "typescript"\n'
            'diagnostics = "typescript-diagnostics.json"\n'
            '[codegen.targets.python]\ntransports = ["sse"]\nlanguage = "python"\n'
            'output = "."\npackage = "sdk"\n'
            'diagnostics = "python-diagnostics.json"\nstrict = true\n'
            f'python-http-client = "{args.http_client}"\n',
            encoding="utf-8",
        )
        run("--help")
        if args.core_only:
            assert importlib.util.find_spec("jinja2") is None
            assert importlib.util.find_spec("jsonschema") is None
            assert importlib.util.find_spec("httpx") is None
            assert importlib.util.find_spec("httpx2") is None
            failed = run(expected=2)
            assert "fastapi-canon[codegen]" in failed.stderr
            print("Installed core CLI reports the missing codegen extra clearly")
            return
        assert importlib.util.find_spec(args.http_client) is not None
        unselected = "httpx" if args.http_client == "httpx2" else "httpx2"
        assert importlib.util.find_spec(unselected) is None
        run()
        contract = json.loads((working / "contracts/openapi.json").read_text())
        assert contract["openapi"] == "3.2.0"
        for language, output, client_file in [
            ("typescript", "typescript", "src/client.ts"),
            ("python", "sdk", "client.py"),
        ]:
            report = json.loads((working / f"{language}-diagnostics.json").read_text())
            assert report["version"] == 1
            assert report["generation"]["generator_version"] == args.expected_version
            assert report["generation"]["target"] == language
            assert report["generation"]["python_http_client"] == (
                args.http_client if language == "python" else None
            )
            assert len(report["generation"]["schema_sha256"]) == 64
            manifest = json.loads(
                (working / output / ".canon-app-sdk.json").read_text()
            )
            assert manifest["generation"] == report["generation"]
            relative = f"sdk/{client_file}" if language == "python" else client_file
            assert relative in manifest["files"]
            assert report["validation"]["full_json_schema"] is False
            assert report["validation"]["events"] == {
                "phase": "iteration",
                "json_decoding": True,
                "schema_validation": language == "python",
            }
            if language == "python":
                assert report["diagnostics"] == []
            run("--check")
            target = working / output / client_file
            original = target.read_bytes()
            target.write_bytes(original + b"\n")
            run("--check", expected=1)
            assert target.read_bytes() == original + b"\n"
            run()
        consumer = """
import asyncio
import httpx
from pydantic import ValidationError
from sdk import ApiClient, Event, EventStreamParseError, RequestOptions
async def main():
    for invalid in ('x', 'Bad', 'x' * 21):
        try:
            Event(type='event', text=invalid)
        except ValidationError:
            pass
        else:
            raise AssertionError('Generated scalar constraint was lost')
    payload = 'data: {"type":"event","text":"packaged"}\\n\\n'
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type":"text/event-stream"},
            content=payload)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        async with ApiClient("http://example.test", http_client=http) as client:
            for arguments in ({'run_id': 'bad'}, {'run_id': 'run_ok', 'limit': 0}):
                try:
                    client.events(**arguments)
                except ValidationError:
                    pass
                else:
                    raise AssertionError('Invalid request must fail at method call')
            try:
                client.create_events(body={'prompt': 'x'})
            except ValidationError:
                pass
            else:
                raise AssertionError('Invalid body must fail at method call')
            assert not requests
            events = [event async for event in client.events(run_id='run_ok')]
            assert events[0].text == "packaged"
            payload = 'data: {"type":"future"}\\n\\n' + payload
            try:
                await anext(client.events(run_id='run_ok'))
            except EventStreamParseError:
                pass
            else:
                raise AssertionError('Default union must reject unknown events')
            events = [event async for event in client.events(
                run_id='run_ok',
                options=RequestOptions(unknown_events='ignore'))]
            assert len(events) == 1 and events[0].text == 'packaged'
            payload = 'data: {"type":"event","text":"Bad"}\\n\\n'
            try:
                await anext(client.events(
                    run_id='run_ok',
                    options=RequestOptions(unknown_events='ignore')))
            except EventStreamParseError as error:
                assert error.operation_id == 'events'
                assert error.category == 'invalid_event_schema'
                assert error.validation_errors
                assert all('input' not in detail for detail in error.validation_errors)
            else:
                raise AssertionError('Known invalid events must still fail')
asyncio.run(main())
"""
        consumer = consumer.replace(
            "import httpx\n", f"import {args.http_client} as httpx\n", 1
        )
        subprocess.run(
            [sys.executable, "-c", consumer], cwd=working, check=True, timeout=30
        )
        compiler = (
            Path(__file__).resolve().parents[2] / "node_modules/typescript/bin/tsc"
        )
        node = shutil.which("node")
        assert node and compiler.is_file(), (
            "Run pnpm install --frozen-lockfile --ignore-scripts first"
        )
        subprocess.run(
            [
                node,
                str(compiler),
                "--strict",
                "--target",
                "ES2022",
                "--rewriteRelativeImportExtensions",
                "--module",
                "ESNext",
                "--moduleResolution",
                "Bundler",
                "--skipLibCheck",
                "--lib",
                "ES2022,DOM,DOM.Iterable,ESNext.Disposable",
                "--noEmit",
                "typescript/src/index.ts",
            ],
            cwd=working,
            check=True,
            timeout=30,
        )
    print(
        f"Installed CLI produces usable clients with only {args.http_client} installed"
    )


if __name__ == "__main__":
    _main()
