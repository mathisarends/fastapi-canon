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
from fastapi import WebSocket as FastAPIWebSocket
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


def _main() -> None:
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
    if importlib.util.find_spec("jsonschema") and importlib.util.find_spec("jinja2"):
        _offline_sse_codegen()
        _generation_pipeline()
    from fastapi_canon import (
        Composition,
        ErrorOptions,
        Feature,
        Inject,
        Router,
        WebSocket,
    )

    routers = []

    _cli("generate")
    if not (
        importlib.util.find_spec("jsonschema") and importlib.util.find_spec("jinja2")
    ):
        _core_generation_diagnostics()
    _cli("db")
    _skill_check()
    _shared_problem_check()
    http = Router()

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

    streams = Router()

    @streams.get("/events", response_class=EventSourceResponse, operation_id="events")
    async def events() -> AsyncIterator[Event]:
        yield Event()

    routers.append(streams)
    _cli("sse")
    from fastapi_canon.websockets import (
        CanonWebSocketRouter,
        Middleware,
        Socket,
        WebSocketNamespace,
    )

    endpoint = WebSocket("/rpc", default_namespace="health", name="rpc")

    @endpoint.method("ping")
    async def ping() -> str:
        return "pong"

    rpc = Router(namespace="health")
    rpc.include_websocket(endpoint)

    @rpc.socket("/messages", name="messages")
    async def messages(message: SocketInput) -> SocketOutput:
        return SocketOutput(value=message.value + 1)

    @rpc.socket("/session", name="session")
    async def session(socket: Inject[Socket[SocketInput, SocketOutput]]) -> None:
        await socket.send(SocketOutput(value=0))
        async for message in socket:
            await socket.send(SocketOutput(value=message.value + 1))

    routers.append(rpc)
    rpc_service = CanonWebSocketRouter()
    rpc_service.socket(endpoint.path, namespaces=endpoint.namespaces)
    rpc_service.socket("/messages", messages, name="messages")
    rpc_service.socket("/session", session, name="session")

    async def connection_label() -> str:
        return "ready"

    async def custom(socket: FastAPIWebSocket, label: Inject[str]) -> None:
        await socket.accept()
        await socket.send_text(label)
        await socket.close()

    custom_rpc = CanonWebSocketRouter(
        context=connection_label, middleware=[Middleware()]
    )
    custom_rpc.socket(
        "/custom", namespaces=[WebSocketNamespace("custom")], serve=custom
    )
    routers.append(custom_rpc)
    _cli("websockets")

    app = Composition(
        features=(Feature(name="installed", routers=routers),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    ).build(app)
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert '"type":"ready"' in client.get("/events").text
        with client.websocket_connect("/rpc") as websocket:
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
    if importlib.util.find_spec("jinja2"):
        _rpc_codegen(rpc_service)
    example = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "examples/stack_service.py")
    )
    stack = example["create_app"]()
    with TestClient(stack) as client:
        assert client.post("/counter").json() == {"value": 1}
        assert '"value":1' in client.get("/counter/events").text
        with client.websocket_connect("/rpc") as websocket:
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
            "from fastapi_canon import Router, Error, Feature\n"
            "class Missing(Exception): pass\n"
            "missing = Error(error=Missing, status=404, code='missing')\n"
            "router = Router()\n"
            "feature = Feature(name='api', routers=[router], errors=[missing])\n"
            "@router.get('/')\n"
            "def endpoint(): raise Missing()\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "fastapi_canon.checks",
                str(root),
                "--strict",
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 1, result.stderr
        report = json.loads(result.stdout)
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
                "fastapi_canon.checks",
                str(root),
                "--strict",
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
            '[codegen.targets.python]\ngenerator = "sse"\n'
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


def _offline_sse_codegen() -> None:
    contract = (
        Path(__file__).resolve().parents[1] / "tests/fixtures/sse/models.openapi.json"
    )
    with tempfile.TemporaryDirectory(prefix="canon-offline-") as temporary:
        for language in ("python", "typescript"):
            command = [
                sys.executable,
                "-I",
                "-m",
                "fastapi_canon",
                "sse",
                "generate",
                "--schema",
                str(contract),
                "--language",
                language,
                "--output",
                str(Path(temporary) / language),
            ]
            subprocess.run(command, cwd=temporary, check=True, timeout=30)
            subprocess.run([*command, "--check"], cwd=temporary, check=True, timeout=30)


def _generation_pipeline() -> None:
    document = {
        "openapi": "3.2.0",
        "info": {"title": "Health", "version": "1"},
        "paths": {},
    }
    with tempfile.TemporaryDirectory(prefix="canon-generation-") as temporary:
        root = Path(temporary)
        contracts = root / "contracts"
        contracts.mkdir()
        (contracts / "openapi.json").write_text(json.dumps(document), encoding="utf-8")
        (root / "fastapi-canon.toml").write_text(
            '[codegen]\nversion = 2\napp = "must_not_import:app"\n'
            'contracts = "contracts"\n'
            '[codegen.targets.streams]\ngenerator = "sse"\n'
            'language = "python"\noutput = "streams"\n',
            encoding="utf-8",
        )
        command = [sys.executable, "-I", "-m", "fastapi_canon", "generate", "--offline"]
        subprocess.run(command, cwd=root, check=True, timeout=30)
        subprocess.run([*command, "--check"], cwd=root, check=True, timeout=30)
        assert (root / "streams/.fastapi-canon-sse.json").is_file()


def _rpc_codegen(rpc_service) -> None:
    from fastapi_canon.websockets.codegen import (
        PythonClientOptions,
        TypeScriptClientOptions,
        generate_python_client,
        generate_typescript_client,
    )
    from fastapi_canon.websockets.testing import InMemorySocketFactory

    document = rpc_service.contract(title="Health", base_url="ws://test").to_openrpc()
    with tempfile.TemporaryDirectory(prefix="canon-rpc-client-") as temporary:
        working = Path(temporary)
        python_options = PythonClientOptions(
            package="health_client",
            client_name="HealthClient",
            with_transport="websocket",
        )
        typescript_options = TypeScriptClientOptions(with_transport="websocket")
        generate_python_client(document, working / "health_client", python_options)
        generate_typescript_client(document, working / "typescript", typescript_options)
        assert not generate_python_client(
            document, working / "health_client", python_options, check=True
        )
        assert not generate_typescript_client(
            document, working / "typescript", typescript_options, check=True
        )
        sys.path.insert(0, temporary)
        try:
            generated = importlib.import_module("health_client")

            async def consume() -> None:
                async with (
                    InMemorySocketFactory(rpc_service) as factory,
                    generated.HealthClient.connect(
                        socket_factory=factory, socket_connection_factory=factory
                    ) as client,
                ):
                    assert await client.health.ping() == "pong"
                    async with client.health.messages() as socket:
                        await socket.send(generated.SocketInput(value=41))
                        result = await socket.receive()
                        assert isinstance(result, generated.SocketOutput)
                        assert result.value == 42
                    async with client.health.session() as socket:
                        assert (await socket.receive()).value == 0
                        await socket.send(generated.SocketInput(value=41))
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
                "--module",
                "ESNext",
                "--moduleResolution",
                "Bundler",
                "--lib",
                "ES2022,DOM,ESNext.Disposable",
                "--skipLibCheck",
                "--noEmit",
                "typescript/index.ts",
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

    @authenticated(error=authentication_required)
    async def signed_in(verified: None = Depends(require_user)) -> User:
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
            public = Composition(features=(feature,), errors=problems).build(FastAPI())
            assert TestClient(public).get("/policy").status_code == 200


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
        add = Scoped(container, Add)
        assert await add(increment=2) == 42
        assert events == ["open", "close"]
        assert await add(increment=3) == 43
        assert events == ["open", "close", "open", "close"]


def _shared_problem_check() -> None:
    from fastapi_canon import Composition, Error, ErrorOptions, Feature, Router

    class Missing(Exception):
        pass

    missing = Error(
        error=Missing,
        status=404,
        code="item_missing",
        title="Item missing",
        extensions={"replacement": None},
    )
    router = Router()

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
