import asyncio
import faulthandler
import importlib
import importlib.util
import json
import logging
import runpy
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from enum import StrEnum
from importlib.metadata import version
from logging.handlers import BufferingHandler
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Header
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict
from starlette.websockets import WebSocketDisconnect

_MODULES = ("fastapi_canon", "fastapi_canon.sse", "fastapi_canon.websockets")
_SCOPED_SMOKE_TIMEOUT_SECONDS = 5
_SMOKE = Path(__file__).resolve().parent / "smoke"


class EventType(StrEnum):
    READY = "ready"


class Event(BaseModel):
    type: Literal[EventType.READY] = EventType.READY
    value: int = 1


class SocketInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int


class SocketOutput(BaseModel):
    value: int


def _main() -> None:  # noqa: C901, PLR0915 -- runs its steps in order
    selected = set(sys.argv[1:])
    assert importlib.util.find_spec("rpckit") is None
    assert importlib.util.find_spec("fastapi_wsrpc") is None
    for legacy in ("fastapi_streams", "fastapi_rpckit", "fastapi_webrtc"):
        assert importlib.util.find_spec(legacy) is None
    for module in _MODULES:
        installed = importlib.import_module(module)
        assert Path(installed.__file__).resolve().is_relative_to(Path(sys.prefix))
        if hasattr(installed, "__version__"):
            assert installed.__version__ == version("fastapi-canon")
    assert not ({"sqlalchemy", "alembic", "aiosqlite", "asyncpg"} & sys.modules.keys())
    app = FastAPI()
    codegen = all(
        importlib.util.find_spec(name) for name in ("jsonschema", "jinja2", "ruff")
    )
    if "--codegen" in selected:
        assert codegen, "The codegen extra must install jsonschema, Jinja and Ruff"
    if codegen:
        _generation_from_saved_contract()
    from fastapi_canon import (
        Composition,
        ErrorOptions,
        Feature,
        Inject,
        Router,
        WebSocket,
        gate,
        public,
    )

    routers = []

    _cli("generate")
    _cli("contracts")
    if not codegen:
        _core_generation_diagnostics()
    _cli("db")
    _skill_check()
    _shared_problem_check()
    http = Router(requires=public)

    @http.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    routers.append(http)
    _canon_check()
    asyncio.run(_scoped_check())
    _request_logging_check()
    for script in ("telemetry.py", "integrations.py"):
        subprocess.run(
            [sys.executable, "-I", str(_SMOKE / script), *sys.argv[1:]], check=True
        )

    streams = Router(requires=public)

    @streams.get("/events", response_class=EventSourceResponse, operation_id="events")
    async def events() -> AsyncIterator[Event]:
        yield Event()

    routers.append(streams)
    from fastapi_canon.websockets import Middleware, Socket

    sockets = Router(
        requires=public,
        namespace="health",
        websocket=WebSocket("/ws", name="methods"),
    )

    @sockets.ws.method(requires=public, name="ping")
    async def ping() -> str:
        return "pong"

    @sockets.socket("/messages", name="messages")
    async def messages(message: SocketInput) -> SocketOutput:
        return SocketOutput(value=message.value + 1)

    @sockets.socket("/session", name="session")
    async def session(socket: Inject[Socket[SocketInput, SocketOutput]]) -> None:
        await socket.send(SocketOutput(value=0))
        async for message in socket:
            await socket.send(SocketOutput(value=message.value + 1))

    @gate()
    async def connection_label() -> str:
        return "ready"

    @sockets.socket(
        "/custom", name="custom", requires=connection_label, middleware=[Middleware()]
    )
    async def custom(socket: Inject[Socket], label: Inject[str]) -> None:
        await socket.send(label)

    routers.append(sockets)

    app = Composition(
        features=(Feature(name="installed", routers=routers),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    ).build(app)
    if "--server" in selected:
        import uvicorn

        config = uvicorn.Config(app, log_config=None)
        config.load()
        assert config.ws_protocol_class is not None
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert '"type":"ready"' in client.get("/events").text
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json({"jsonrpc": "2.0", "id": 1, "method": "health.ping"})
            assert websocket.receive_json()["result"] == "pong"
        with client.websocket_connect("/messages") as websocket:
            websocket.send_json({"value": 41})
            assert websocket.receive_json() == {"value": 42}
            websocket.send_json({"value": "secret"})
            try:
                websocket.receive_json()
            except WebSocketDisconnect as error:
                assert error.code == 1002
                assert "secret" not in error.reason
            else:
                raise SystemExit("Typed socket accepted an invalid message")
        with client.websocket_connect("/session") as websocket:
            assert websocket.receive_json() == {"value": 0}
            websocket.send_json({"value": 41})
            assert websocket.receive_json() == {"value": 42}
        with client.websocket_connect("/custom") as websocket:
            assert websocket.receive_text() == "ready"
    assert app.openapi()["openapi"]
    _authentication_gates()
    if codegen:
        _websocket_codegen(app)
    example = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "examples/stack_service.py")
    )
    stack = example["create_app"]()
    with TestClient(stack) as client:
        assert client.post("/counter").json() == {"value": 1}
        assert '"value":1' in client.get("/counter/events").text
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json(
                {"jsonrpc": "2.0", "id": 1, "method": "counter.increment"}
            )
            assert websocket.receive_json()["result"] == {"value": 2}
        counter = client.portal.call(
            stack.state.dishka_container.get, example["Counter"]
        )
    assert counter.closed
    print(f"Installed artifact checks passed: {', '.join(sorted(selected))}")


def _request_logging_check() -> None:
    from fastapi_canon import Composition

    logger = logging.getLogger("fastapi_canon.access")
    previous_level = logger.level
    capture = BufferingHandler(10)
    logger.setLevel(logging.INFO)
    logger.addHandler(capture)
    try:
        app = Composition(request_logging=True).build(FastAPI())
        with TestClient(app) as client:
            assert client.get("/absent?secret=hidden").status_code == 404
        assert len(capture.buffer) == 1
        record = capture.buffer[0]
        assert record.event == "http.request.completed"
        assert record.method == "GET" and record.status == 404
        assert record.route is None and record.duration_ms >= 0
        assert not hasattr(record, "trace_id")
        assert "hidden" not in str(vars(record))
    finally:
        logger.removeHandler(capture)
        logger.setLevel(previous_level)
        capture.close()


def _canon_check() -> None:
    with tempfile.TemporaryDirectory(prefix="canon-check-") as temporary:
        root = Path(temporary)
        source = root / "api.py"
        source.write_text(
            "from fastapi_canon import Router, Error, Feature, public\n"
            "class Missing(Exception): pass\n"
            "missing = Error(error=Missing, status=404, code='missing')\n"
            "router = Router(requires=public)\n"
            "feature = Feature(name='api', routers=[router], raises=[missing])\n"
            "@router.get('/')\n"
            "def endpoint(): raise Missing()\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "fastapi_canon",
                "check",
                "errors",
                str(root),
                "--fail-on",
                "warning",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 1, result.stderr
        report = json.loads(result.stdout)["applications"][0]["report"]
        assert report["contract_gaps"] == 1
        assert report["incomplete_operations"] == 0
        source.write_text(
            source.read_text("utf-8").replace(
                "@router.get('/')", "@router.get('/', raises=[missing])"
            ),
            encoding="utf-8",
        )
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "fastapi_canon",
                "check",
                "errors",
                str(root),
                "--fail-on",
                "warning",
                "--require-complete",
            ],
            check=True,
            timeout=30,
        )


def _skill_check() -> None:
    with tempfile.TemporaryDirectory(prefix="canon-skill-") as temporary:
        root = Path(temporary)
        command = [sys.executable, "-I", "-m", "fastapi_canon", "skill", "install"]
        subprocess.run(command, cwd=root, check=True, capture_output=True, timeout=30)
        agents = root / ".agents/skills/fastapi-canon"
        claude = root / ".claude/skills/fastapi-canon"
        expected = {
            path.relative_to(agents): path.read_bytes()
            for path in agents.rglob("*")
            if path.is_file()
        }
        assert Path("SKILL.md") in expected
        assert Path("references/feature.md") in expected
        (agents / "references/feature.md").unlink()
        (claude / "obsolete.md").write_text("Remove on refresh", encoding="utf-8")
        subprocess.run(
            [*command, "--force"],
            cwd=root,
            check=True,
            capture_output=True,
            timeout=30,
        )
        for directory in (agents, claude):
            assert {
                path.relative_to(directory): path.read_bytes()
                for path in directory.rglob("*")
                if path.is_file()
            } == expected


def _cli(name: str) -> None:
    interpreter = Path(sys.executable)
    executable = interpreter.with_name(
        "fastapi-canon.exe" if sys.platform == "win32" else "fastapi-canon"
    )
    subprocess.run(
        [str(executable), name, "--help"], check=True, capture_output=True, timeout=30
    )


def _core_generation_diagnostics() -> None:
    with tempfile.TemporaryDirectory(prefix="canon-core-generation-") as temporary:
        root = Path(temporary)
        (root / "minimal_app.py").write_text(
            "from fastapi import FastAPI\napp = FastAPI()\n"
            "@app.get('/health')\ndef health() -> str: return 'ok'\n",
            encoding="utf-8",
        )
        (root / "fastapi-canon.toml").write_text(
            '[codegen]\nversion = 2\napp = "minimal_app:app"\n'
            '[codegen.targets.python]\ntransports = ["sse"]\n'
            'language = "python"\noutput = "sdk"\n',
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "fastapi_canon",
                "generate",
                "--format",
                "json",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 2, result.stderr
        report = json.loads(result.stdout)
        assert report["schema_version"] == 2 and report["status"] == "error"
        assert "fastapi-canon[codegen]" in report["error"], report
        assert not (root / "contracts").exists() and not (root / "sdk").exists()


def _generation_from_saved_contract() -> None:
    contract = (
        Path(__file__).resolve().parents[1]
        / "tests/fixtures/sse/contracts/openapi.json"
    )
    with tempfile.TemporaryDirectory(prefix="canon-generation-") as temporary:
        root = Path(temporary)
        (root / "contracts").mkdir()
        shutil.copyfile(contract, root / "contracts/openapi.json")
        (root / "fastapi-canon.toml").write_text(
            "[codegen]\nversion = 2\n"
            '[codegen.targets.python]\ntransports = ["sse"]\n'
            'language = "python"\noutput = "."\npackage = "python"\n'
            '[codegen.targets.typescript]\ntransports = ["sse"]\n'
            'language = "typescript"\noutput = "typescript"\n',
            encoding="utf-8",
        )
        command = [sys.executable, "-I", "-m", "fastapi_canon", "generate"]
        subprocess.run(command, cwd=root, check=True, timeout=30)
        subprocess.run([*command, "--check"], cwd=root, check=True, timeout=30)
        for language in ("python", "typescript"):
            assert (root / language / ".canon-app-sdk.json").is_file()


def _websocket_codegen(app: FastAPI) -> None:
    from fastapi_canon.testing import InMemorySocketFactory
    from fastapi_canon.websockets.schema import export_websocket_contract

    document = export_websocket_contract(app, base_url="ws://test")
    assert document is not None
    with tempfile.TemporaryDirectory(prefix="canon-websocket-client-") as temporary:
        working = Path(temporary)
        (working / "contracts").mkdir()
        (working / "contracts/openrpc.json").write_text(
            json.dumps(document), encoding="utf-8"
        )
        (working / "fastapi-canon.toml").write_text(
            """[codegen]
version = 2
[codegen.targets.python]
transports = ["websocket"]
language = "python"
output = "."
package = "health_client"
client-name = "HealthClient"
[codegen.targets.typescript]
transports = ["websocket"]
language = "typescript"
output = "typescript"
""",
            encoding="utf-8",
        )
        command = [sys.executable, "-I", "-m", "fastapi_canon", "generate"]
        subprocess.run(command, cwd=working, check=True, timeout=30)
        subprocess.run([*command, "--check"], cwd=working, check=True, timeout=30)
        sys.path.insert(0, temporary)
        try:
            generated = importlib.import_module("health_client")

            async def consume() -> None:
                async with (
                    InMemorySocketFactory(app) as factory,
                    generated.HealthClient(
                        "http://test",
                        websocket=generated.WebSocketOptions(
                            socket_factory=factory, socket_connection_factory=factory
                        ),
                    ) as client,
                ):
                    assert await client.health.ping() == "pong"
                    async with client.health.messages() as socket:
                        await socket.send(generated.health.SocketInput(value=41))
                        result = await socket.receive()
                        assert isinstance(result, generated.health.SocketOutput)
                        assert result.value == 42
                    async with client.health.session() as socket:
                        assert (await socket.receive()).value == 0
                        await socket.send(generated.health.SocketInput(value=41))
                        assert (await socket.receive()).value == 42

            asyncio.run(consume())
        finally:
            sys.path.remove(temporary)
        node = shutil.which("node")
        compiler = (
            Path(__file__).resolve().parents[1] / "node_modules/typescript/bin/tsc"
        )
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
                "--lib",
                "ES2022,DOM,DOM.Iterable,ESNext.Disposable",
                "--skipLibCheck",
                "--noEmit",
                "typescript/src/index.ts",
            ],
            cwd=working,
            check=True,
            timeout=30,
        )


def _authentication_gates() -> None:
    from fastapi_canon import (
        Composition,
        Error,
        ErrorOptions,
        Feature,
        Router,
        authenticated,
        public,
    )

    class AuthenticationRequired(Exception):
        pass

    class ItemDenied(Exception):
        pass

    authentication_required = Error(
        error=AuthenticationRequired,
        status=401,
        code="authentication_required",
        title="Authentication required",
    )
    item_denied = Error(
        error=ItemDenied, status=401, code="item_denied", title="Item denied"
    )
    problems = ErrorOptions(type_base="https://example.test/problems")

    async def require_user(authorization: str | None = Header(default=None)) -> None:
        if authorization != "Bearer test":
            raise AuthenticationRequired

    class User:
        pass

    @authenticated(denied=authentication_required)
    async def signed_in(
        verified: None = Depends(require_user),  # noqa: ARG001 -- the gate runs the dependency
    ) -> User:
        return User()

    for direct in (False, True):
        router = Router(requires=signed_in if direct else ())
        router.get("/policy", raises=[item_denied])(lambda: "ok")
        feature = Feature(name="policy", routers=[router])
        composition = Composition(
            features=(feature,),
            errors=problems,
            router_factory=None if direct else lambda: Router(requires=signed_in),
        )
        app = composition.build(FastAPI())
        with TestClient(app) as client:
            assert client.get("/policy").json()["code"] == "authentication_required"
            assert (
                client.get("/policy", headers={"Authorization": "Bearer test"}).json()
                == "ok"
            )
        response = app.openapi()["paths"]["/policy"]["get"]["responses"]["401"]
        assert (
            len(response["content"]["application/problem+json"]["schema"]["oneOf"]) == 2
        )
        if not direct:
            accessible = Composition(
                features=(feature,),
                errors=problems,
                router_factory=lambda: Router(requires=public),
            ).build(FastAPI())
            assert TestClient(accessible).get("/policy").status_code == 200


async def _scoped_check() -> None:
    from dishka import Provider, Scope, make_async_container, provide

    from fastapi_canon import Scoped

    events: list[str] = []

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def number(self) -> AsyncIterator[int]:
            events.append("open")
            try:
                yield 40
            finally:
                events.append("close")

    class Add:
        def __init__(self, number: int) -> None:
            self._number = number

        async def __call__(self, *, increment: int) -> int:
            return self._number + increment

    provider = Resources()
    provider.provide(Add, scope=Scope.REQUEST)
    async with (
        asyncio.timeout(_SCOPED_SMOKE_TIMEOUT_SECONDS),
        make_async_container(provider) as container,
    ):
        additions = Scoped(container, Add)
        async with additions.open() as add:
            assert await add(increment=2) == 42
        assert events == ["open", "close"]
        async with additions.open() as add:
            assert await add(increment=3) == 43
        assert events == ["open", "close", "open", "close"]


def _shared_problem_check() -> None:
    from fastapi_canon import (
        Composition,
        Error,
        ErrorOptions,
        Feature,
        Router,
        public,
    )

    class Missing(Exception):
        pass

    missing = Error(
        error=Missing,
        status=404,
        code="item_missing",
        title="Item missing",
        extensions={"replacement": None},
    )
    router = Router(requires=public)

    @router.get("/missing", raises=[missing])
    async def fail() -> None:
        raise Missing("private")

    parent = APIRouter()
    parent.include_router(router)
    app = Composition(
        features=(Feature(name="missing", routers=[parent]),),
        errors=ErrorOptions(type_base="urn:canon:smoke"),
    ).build(FastAPI())
    with TestClient(app) as client:
        response = client.get("/missing")
    payload = response.json()
    assert response.status_code == payload["status"] == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert payload["replacement"] is None
    assert "private" not in response.text
    schema = app.openapi()["components"]["schemas"]["ItemMissingProblem"]
    assert schema["properties"]["type"]["const"] == payload["type"]


if __name__ == "__main__":
    faulthandler.dump_traceback_later(90, exit=True)
    try:
        _main()
    finally:
        faulthandler.cancel_dump_traceback_later()
