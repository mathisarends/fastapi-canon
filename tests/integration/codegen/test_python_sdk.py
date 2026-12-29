import asyncio
import importlib
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum, StrEnum
from pathlib import Path
from types import ModuleType
from typing import Annotated, Any, get_type_hints
from uuid import UUID

import httpx2
import pytest
from fastapi import FastAPI, Form, UploadFile
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket
from websockets import Subprotocol
from websockets.asyncio.client import connect

from examples.canonical_errors.app import create_app
from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket as CanonWebSocket,
    export_contracts,
    public as public_access,
)
from fastapi_canon.codegen import TargetConfig
from fastapi_canon.codegen.cli import main
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.errors import CanonError
from tests.fixtures.app_sdk_empty import app as jobs, received
from tests.fixtures.app_sdk_enums import app as enums
from tests.fixtures.app_sdk_ids import app as tasks
from tests.fixtures.app_sdk_problems import app as problem_app
from tests.fixtures.app_sdk_sessions import app as sessions
from tests.fixtures.app_sdk_sockets import app as sockets, mixed
from tests.fixtures.app_sdk_variables import app as variables
from tests.fixtures.feature_errors import create_app as feature_app
from tests.fixtures.http_retries import app as retry_app
from tests.fixtures.http_statuses import app as reports
from tests.fixtures.python_sdk import app
from tests.fixtures.server import serve


@pytest.fixture(scope="module")
def records_sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    root = tmp_path_factory.mktemp("records")
    config = _project(
        root, package="records_client", settings='include-tags = ["records"]'
    )
    generate(load_config(config))
    return _import(root, "records_client")


def test_python_webrtc_consumer_sees_signaling_and_query_types(tmp_path: Path) -> None:
    config = _project(
        tmp_path,
        "tests.fixtures.app_sdk_webrtc:app",
        "typed_video",
        'operation-names = {"webrtc:sessions.video" = "relay.open"}',
    )
    generate(load_config(config))
    checked = _type_check(
        tmp_path / "clients",
        """from typing import assert_type
from typed_video import Service, SignalingPeer
from typed_video.relay import OpenErrors

async def relay(api: Service) -> None:
    try:
        async with api.relay.open(session_id="id", open_timeout_seconds=2) as peer:
            assert_type(peer, SignalingPeer)
    except OpenErrors as error:
        print(error.problem.code)
    async with api.cameras.watch(camera_id=4, quality="hd", tag=["front"]):
        pass
    api.cameras.watch(camera_id="x", quality="hd")
    api.cameras.watch(camera_id=4, quality="bad")
""",
    )
    assert checked.returncode == 1
    assert "Found 2 diagnostics" in checked.stdout, checked.stdout


async def test_python_sdk_keeps_newtype_wire_types(tmp_path: Path) -> None:
    config = _project(tmp_path, "tests.fixtures.app_sdk_ids:app", "tasks_sdk", "")
    generate(load_config(config))
    sdk = _import(tmp_path, "tasks_sdk")
    async with (
        asyncio.timeout(15),
        serve(tasks) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        hints = get_type_hints(api.tasks.get)
        assert hints["task_id"] is int
        task = await api.tasks.get(task_id=42, owner_id=9)
        assert task.id == 42
        assert task.owner_id == task.owner.id == 9
        assert await api.tasks.select(task_id=task.id) == 42
        assert await api.tasks.owners() == [7, None]
        page = await api.tasks.page()
        assert page.items[0] == await api.tasks.latest()
        assert page.items[0].id == 42


async def test_python_sdk_round_trips_formatted_strings(
    records_sdk: ModuleType,
) -> None:
    record_id, owner, trace = UUID(int=1), UUID(int=2), UUID(int=3)
    utc = datetime.fromisoformat("2026-12-12T19:39:00Z")
    offset = datetime.fromisoformat("2026-12-13T01:09:00.123456+05:30")
    requests: list[httpx2.Request] = []

    async def capture(request: httpx2.Request) -> None:
        await request.aread()
        requests.append(request)

    async with (
        asyncio.timeout(15),
        serve(app) as base,
        httpx2.AsyncClient(event_hooks={"request": [capture]}) as http,
        records_sdk.Service(base.replace("ws://", "http://"), http_client=http) as api,
    ):
        hints = get_type_hints(api.records.save)
        assert hints["record_id"] is hints["owner"] is hints["x_trace"] is UUID
        assert hints["since"] is datetime
        fields = {
            "id": record_id,
            "label": "invalid",
            "relatedIds": [owner],
            "started_at": utc,
        }
        params = {
            "record_id": record_id,
            "owner": owner,
            "x_trace": trace,
            "since": offset,
        }
        body = records_sdk.records.Record(**fields)
        saved = await api.records.save(**params, body=body)
        assert saved.id == record_id and saved.related_ids == [owner]
        assert saved.started_at == utc and saved.label == "invalid"
        assert saved.model_fields_set == {"id", "label", "related_ids", "started_at"}
        request = requests[0]
        assert request.url.path == f"/records/{record_id}"
        assert dict(request.url.params) == {
            "owner": str(owner),
            "since": offset.isoformat(),
        }
        assert request.headers["x-trace"] == str(trace)
        payload = json.loads(request.content)
        assert payload == {
            "id": str(record_id),
            "label": "invalid",
            "relatedIds": [str(owner)],
            "started_at": "2026-12-12T19:39:00Z",
        }

        updated = records_sdk.records.Record(
            **fields, parent_id=owner, finished_at=offset
        )
        saved = await api.records.save(**params, body=updated)
        assert saved.parent_id == owner and saved.finished_at == offset
        assert json.loads(requests[1].content) == {
            **payload,
            "parent_id": str(owner),
            "finished_at": offset.isoformat(),
        }
        cleared = records_sdk.records.Record(**fields, parent_id=None, finished_at=None)
        saved = await api.records.save(**params, body=cleared)
        assert saved.parent_id is saved.finished_at is None
        assert {"parent_id", "finished_at"} <= saved.model_fields_set
        assert json.loads(requests[2].content) == {
            **payload,
            "parent_id": None,
            "finished_at": None,
        }

        naive = utc.replace(tzinfo=None)
        with pytest.raises(ValidationError, match="timezone"):
            records_sdk.records.Record(**{**fields, "started_at": naive})
        with pytest.raises(ValidationError, match="timezone"):
            await api.records.save(**{**params, "since": naive}, body=body)
        assert len(requests) == 3


async def test_python_sdk_decodes_router_gate_errors_before_http_and_sse(
    records_sdk: ModuleType,
) -> None:
    since = datetime.fromisoformat("2026-12-12T19:39:00Z")
    owner = UUID(int=1)
    missing = UUID(int=0)
    body = records_sdk.records.Record(
        id=missing, label="test", relatedIds=[], started_at=since
    )
    async with (
        asyncio.timeout(15),
        serve(app) as base,
        records_sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        with pytest.raises(records_sdk.ProblemError) as http:
            await api.records.save(
                record_id=missing, owner=owner, x_trace=owner, since=since, body=body
            )
        assert isinstance(http.value.problem, records_sdk.records.RecordMissingProblem)
        with pytest.raises(records_sdk.ProblemError) as stream:
            await anext(
                api.records.events(record_id=UUID(int=2), since=since, owners=[owner])
            )
        assert isinstance(stream.value.problem, records_sdk.records.AccessDeniedProblem)


async def test_python_sdk_stream_uses_the_same_record_model_and_formats(
    records_sdk: ModuleType,
) -> None:
    record_id = UUID(int=1)
    owners = [UUID(int=2), UUID(int=3)]
    since = datetime.fromisoformat("2026-12-12T19:39:00-03:00")
    async with (
        asyncio.timeout(15),
        serve(app) as base,
        records_sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        stream = api.records.events(record_id=record_id, since=since, owners=owners)
        assert [event async for event in stream] == [
            records_sdk.records.Record(
                id=record_id, label="event", relatedIds=owners, started_at=since
            )
        ]


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("id", "invalid"),
        ("relatedIds", ["invalid"]),
        ("relatedIds", [UUID(int=1).hex]),
        ("started_at", "invalid"),
        ("started_at", "2026-12-12T19:39:00"),
        ("started_at", "1700000000"),
        ("started_at", 1700000000),
    ],
)
def test_python_sdk_rejects_malformed_response_fields(
    records_sdk: ModuleType, field: str, invalid: object
) -> None:
    payload = {
        "id": str(UUID(int=1)),
        "label": "test",
        "relatedIds": [],
        "started_at": "2026-12-12T19:39:00Z",
    }
    with pytest.raises(ValidationError) as error:
        records_sdk.records.Record.model_validate_json(
            json.dumps({**payload, field: invalid})
        )
    assert error.value.errors()[0]["loc"][0] == field


async def test_http_package_executes_typed_requests_and_releases_downloads(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    assert generate(load_config(config))[1].status == "updated"
    sdk = _import(tmp_path, "transfer_client")
    assert not (tmp_path / "clients/transfer_client/sse").exists()
    assert not (tmp_path / "clients/transfer_client/websocket").exists()
    timeouts = []

    async def record(request: httpx2.Request) -> None:
        timeouts.append(request.extensions["timeout"]["read"])

    async with (
        asyncio.timeout(15),
        serve(app) as base,
        httpx2.AsyncClient(event_hooks={"request": [record]}) as http,
    ):
        url = base.replace("ws://", "http://")
        async with sdk.Service(
            url, http_client=http, headers={"Authorization": "Bearer token"}
        ) as api:
            assert not hasattr(api, "internal")
            note = sdk.items.notes.Entry(
                item=sdk.items.notes.Note(kind="note", text="Hello")
            )
            args = {"key": "A #?", "body": note, "x_trace": "trace", "tags": ["1", "2"]}
            saved = await api.items.notes.save(**args, timeout_seconds=1.5)
            assert isinstance(saved, sdk.items.notes.Entry)
            assert isinstance(saved.item, sdk.items.notes.Note)
            assert saved.item.text == "A #?|Hello|trace|Bearer token|1|2"
            assert timeouts == [1.5]
            with pytest.raises(sdk.RequestValidationError) as failure:
                await api.items.notes.save(**args, page=0)
            assert isinstance(failure.value, sdk.ApiError)
            assert failure.value.status == 422
            assert failure.value.code == "validation_error"
            assert failure.value.issues[0].path == ["query", "page"]
            assert failure.value.message == failure.value.problem.title
            problem = failure.value.problem
            assert (problem.status, problem.code) == (422, "validation_error")
            assert problem.issues[0].path == ["query", "page"]
            assert problem.detail is None and problem.instance is None
            assert await api.send_data(body=b"\x00\xff") is None
            async with api.files.download() as response:
                assert not response.is_closed
                async for chunk in response.aiter_bytes(chunk_size=2):
                    assert chunk == b"ab"
                    break
            assert response.is_closed
            async with api.files.download() as pending:
                await api.aclose()
                assert pending.is_closed
        assert not http.is_closed
        assert (await http.get(url + "/internal")).json() is True
    async with asyncio.timeout(5), sdk.Service(url) as disconnected:
        with pytest.raises(sdk.TransportError) as failure:
            await disconnected.send_data(body=b"offline")
        assert isinstance(failure.value.__cause__, httpx2.TransportError)


async def test_python_client_timeout_applies_unless_a_call_overrides_it(
    tmp_path: Path,
) -> None:
    server = FastAPI()

    @server.get("/ping", operation_id="health.ping", response_model=int)
    async def ping() -> int:
        return 1

    sdk = _http_sdk(tmp_path, server, "timeout_client")
    timeouts = []

    async def record(request: httpx2.Request) -> None:
        timeouts.append(request.extensions["timeout"]["read"])

    async with (
        serve(server) as base,
        httpx2.AsyncClient(timeout=7, event_hooks={"request": [record]}) as pool,
    ):
        url = base.replace("ws://", "http://")
        limited = sdk.Service(url, http_client=pool, timeout_seconds=10)
        await limited.health.ping()
        await limited.health.ping(timeout_seconds=120)
        await limited.health.ping(timeout_seconds=None)
        await sdk.Service(url, http_client=pool).health.ping()
    assert timeouts == [10, 120, None, 7]


async def test_python_sdk_distinguishes_json_strings_from_plain_text(
    tmp_path: Path,
) -> None:
    server = FastAPI()

    @server.get(
        "/documents/{str}/{mode}",
        operation_id="documents.read",
        response_model=str,
        responses={200: {"content": {"text/plain": {}}}},
    )
    async def read(mode: str, str: str) -> Response:
        if mode == "json":
            return JSONResponse(str)
        return PlainTextResponse(str)

    sdk = _http_sdk(tmp_path, server, "documents_client")
    async with (
        serve(server) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        for mode in ("json", "text"):
            assert await api.documents.read(str="{mode}", mode=mode) == "{mode}"


class Shade(Enum):
    DARK = "dark"


def _upload_server() -> FastAPI:
    server = FastAPI()

    @server.post("/files", operation_id="files.upload")
    async def upload(
        files: list[UploadFile],
        title: Annotated[str, Form()],
        tags: Annotated[list[str] | None, Form()] = None,
        cover: UploadFile | None = None,
    ) -> list[str | None]:
        parts = [
            f"{file.filename}:{file.content_type}:{(await file.read()).decode()}"
            for file in files
        ]
        return [*parts, title, ",".join(tags or ()), cover and cover.filename]

    @server.post("/values", operation_id="files.values")
    async def values(
        file: UploadFile,
        public: Annotated[bool, Form()],
        ratio: Annotated[float, Form()],
        shade: Annotated[Shade, Form()],
        days: Annotated[list[date], Form()],
        at: Annotated[datetime, Form()],
        price: Annotated[Decimal, Form()],
        owner: Annotated[UUID, Form(alias="owner-id")],
    ) -> list[str]:
        scalars = (public, ratio, shade.value, *days, at.isoformat(), price, owner)
        return [str(value) for value in scalars]

    return server


@pytest.mark.parametrize("http_client", ["httpx2", "httpx"])
async def test_python_sdk_repeats_listed_form_fields_and_omits_none(
    tmp_path: Path, http_client: str
) -> None:
    server = _upload_server()
    sdk = _http_sdk(
        tmp_path,
        server,
        f"uploads_{http_client}",
        settings=f'python-http-client = "{http_client}"',
    )
    named = ("a.txt", b"a", "text/plain")
    first, second = "a.txt:text/plain:a", "upload:application/octet-stream:b"
    async with (
        serve(server) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        for files, sent in [
            (b"b", [second]),
            (named, [first]),
            ([named, b"b"], [first, second]),
            ((b"b", named), [second, first]),
        ]:
            body = {"files": files, "title": "t", "tags": None, "cover": None}
            assert await api.files.upload(body=body) == [*sent, "t", "", None]
        body = {"files": b"b", "title": "t", "tags": ("x", "y"), "cover": named}
        assert await api.files.upload(body=body) == [second, "t", "x,y", "a.txt"]


async def test_python_sdk_sends_native_values_in_forms(tmp_path: Path) -> None:
    server = _upload_server()
    sdk = _http_sdk(tmp_path, server, "values_client")
    body = {
        "file": b"",
        "public": False,
        "ratio": 1e-7,
        "shade": Shade.DARK,
        "days": [date(2026, 1, 2), date(2026, 1, 3)],
        "at": datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
        "price": Decimal("1.10"),
        "owner-id": UUID(int=1),
    }
    async with (
        serve(server) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        assert await api.files.values(body=body) == [
            "False",
            "1e-07",
            "dark",
            "2026-01-02",
            "2026-01-03",
            "2026-01-02T03:04:00+00:00",
            "1.10",
            str(UUID(int=1)),
        ]


def test_python_consumer_sees_the_fields_of_a_form(tmp_path: Path) -> None:
    _http_sdk(tmp_path, _upload_server(), "typed_uploads")
    calls = """from uuid import UUID
from typed_uploads import Service
from typed_uploads.files import FilesUploadForm

async def use(api: Service, contents: list[bytes], key: UUID) -> None:
    form: FilesUploadForm = {"files": contents, "title": "t"}
    await api.files.upload(body=form)
    await api.files.upload(body={"files": b"a", "title": "t", "tags": None})
    await api.files.upload(
        body={"files": [("a.txt", b"a", "text/plain"), b"b"], "title": "t"}
    )
    await api.files.values(
        body={"file": b"", "public": True, "ratio": 1, "shade": "dark",
              "days": ["2026-01-02"], "at": "2026-01-02T03:04:00Z",
              "price": "1.10", "owner-id": key}
    )
"""
    checked = _type_check(tmp_path / "clients", calls)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    wrong = """    await api.files.upload(body={"files": b"a"})
    await api.files.upload(body={"files": b"a", "title": "t", "tag": "x"})
    await api.files.upload(body={"files": "a.txt", "title": "t"})
"""
    checked = _type_check(tmp_path / "clients", calls + wrong)
    assert "Missing required key 'title'" in checked.stdout, checked.stdout
    assert 'Unknown key "tag"' in checked.stdout, checked.stdout
    assert 'value of type `Literal["a.txt"]`' in checked.stdout, checked.stdout


async def test_python_download_checks_media_before_exposing_the_stream(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path, package="download_client")
    generate(load_config(config))
    sdk = _import(tmp_path, "download_client")
    reads = []

    async def chunks() -> AsyncIterator[bytes]:
        reads.append(True)
        yield b"abc"

    async def send(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["accept"] == "application/octet-stream"
        return reply

    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(send)) as http,
        sdk.Service("https://example.test", http_client=http) as api,
    ):
        for headers in ({"Content-Type": "text/html; charset=utf-8"}, {}):
            reply = httpx2.Response(200, headers=headers, content=chunks())
            with pytest.raises(sdk.ProtocolError) as failure:
                async with api.files.download():
                    pytest.fail("unexpected media reached the download consumer")
            assert failure.value.status == 200
            assert reply.is_closed
            assert not reads
        reply = httpx2.Response(
            200,
            headers={"Content-Type": "Application/Octet-Stream; version=1"},
            content=chunks(),
        )
        async with api.files.download() as response:
            assert not reads
            assert await response.aread() == b"abc"
        assert reply.is_closed


async def test_python_sdk_separates_answers_from_connection_failures(
    tmp_path: Path,
) -> None:
    server = FastAPI()

    @server.get("/counts/{mode}", operation_id="counts.read", response_model=int)
    async def read(mode: str) -> Response:
        if mode == "undeclared":
            return JSONResponse(1, status_code=201)
        if mode == "media":
            return PlainTextResponse("1")
        if mode == "shape":
            return JSONResponse({"count": "many"})
        if mode.startswith("encoding"):
            return Response(
                b"not gzip",
                status_code=503 if mode == "encoding-error" else 200,
                media_type="application/json",
                headers={"content-encoding": "gzip"},
            )
        return PlainTextResponse("down", status_code=503)

    sdk = _http_sdk(tmp_path, server, "counts_client")
    async with (
        serve(server) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        with pytest.raises(sdk.ProtocolError) as undeclared:
            await api.counts.read(mode="undeclared")
        with pytest.raises(sdk.ProtocolError) as media:
            await api.counts.read(mode="media")
        with pytest.raises(sdk.ProtocolError) as shape:
            await api.counts.read(mode="shape")
        with pytest.raises(sdk.ProtocolError) as encoding:
            await api.counts.read(mode="encoding")
        with pytest.raises(sdk.HttpError) as unreadable:
            await api.counts.read(mode="encoding-error")
        with pytest.raises(sdk.HttpError) as status:
            await api.counts.read(mode="status")
    assert undeclared.value.status == 201
    assert media.value.status == shape.value.status == encoding.value.status == 200
    assert isinstance(shape.value.__cause__, ValidationError)
    assert isinstance(encoding.value.__cause__, httpx2.DecodingError)
    assert isinstance(unreadable.value.__cause__, httpx2.DecodingError)
    assert unreadable.value.status == status.value.status == 503
    for answer in (shape.value, status.value):
        assert isinstance(answer, sdk.ApiError)
        assert not isinstance(answer, sdk.TransportError)
    assert issubclass(sdk.ProblemError, sdk.ApiError)
    assert issubclass(sdk.TransportError, sdk.ApiError)


async def test_python_sdk_keeps_http_imports_distinct_from_contract_names(
    tmp_path: Path,
) -> None:
    server = FastAPI()

    class Timeout(BaseModel):
        id: UUID

    @server.get("/timeouts/{parameter}", operation_id="timeouts.get")
    async def get_timeout(parameter: UUID) -> Timeout:
        return Timeout(id=parameter)

    sdk = _http_sdk(tmp_path, server, "timeouts_client")
    async with (
        serve(server) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        hints = get_type_hints(api.timeouts.get)
        assert hints["timeout_seconds"] is sdk.transport.options.Timeout
        assert hints["return"] is sdk.timeouts.Timeout
        key = UUID(int=1)
        assert await api.timeouts.get(parameter=key) == sdk.timeouts.Timeout(id=key)


async def test_python_sdk_renews_a_shared_session(tmp_path: Path) -> None:  # noqa: C901 -- one scenario with shared setup
    config = _project(
        tmp_path, "examples.canonical_errors.app:create_app", "session_client", ""
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "session_client")
    server = create_app()
    expired: list[str] = []
    seen: list[tuple[str, str]] = []
    challenged = asyncio.Event()

    async def credentials(context: object) -> dict[str, str]:
        return {"Authorization": f"Bearer {len(expired)}"}

    async def refresh(context: Any) -> None:
        expired.append(context.transport)

    def authenticate(app: ASGIApp) -> ASGIApp:
        async def guard(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http":
                auth = Request(scope).headers["authorization"]
                seen.append((scope["path"], auth))
                if auth == "Bearer 0":
                    if len(seen) == 2:
                        challenged.set()
                    await challenged.wait()
                    await Response(status_code=401)(scope, receive, send)
                    return
            elif scope["type"] == "websocket":
                ws = WebSocket(scope, receive, send)
                auth = ws.headers["authorization"]
                seen.append((scope["path"], auth))
                if auth == "Bearer 1":
                    await ws.send_denial_response(Response(status_code=401))
                    return
                if auth == "Bearer 2":
                    await ws.accept()
                    await ws.close(code=1008, reason="credentials_expired")
                    return
            await app(scope, receive, send)

        return guard

    server.add_middleware(authenticate)
    auth = sdk.ClientAuth(get_credentials=credentials, on_credentials_expired=refresh)
    async with (
        asyncio.timeout(15),
        serve(server) as base,
        httpx2.AsyncClient() as http,
        sdk.Service(
            base.replace("ws://", "http://"), http_client=http, auth=auth
        ) as api,
    ):
        stream = api.projects.events(project_id=1)
        project, event = await asyncio.gather(
            api.projects.get(project_id=1), anext(stream)
        )
        await stream.aclose()
        assert project.id == event.sequence == 1
        assert expired in (["http"], ["sse"])
        with pytest.raises(sdk.WebSocketError) as lost:
            await api.projects.cancel(project_id=1)
        assert isinstance(lost.value, sdk.TransportError)
        assert issubclass(sdk.WebSocketConnectError, sdk.TransportError)
        assert not issubclass(sdk.WebSocketRemoteError, sdk.TransportError)
        assert issubclass(sdk.WebSocketRemoteError, sdk.ApiError)
        assert expired[1:] == ["websocket"]
        assert seen[-2:] == [("/ws", "Bearer 1"), ("/ws", "Bearer 2")]
        await api.projects.cancel(project_id=1)
        assert expired[1:] == ["websocket", "websocket"]
        assert seen[-1] == ("/ws", "Bearer 3")


async def test_socket_and_binary_handshakes_share_credentials_without_http(
    tmp_path: Path,
) -> None:
    package = "ws_credentials_sdk"
    config = _project(
        tmp_path,
        "tests.fixtures.app_sdk_sockets:mixed",
        package,
        'transports = ["websocket"]',
    )
    generate(load_config(config))
    sdk = _import(tmp_path, package)
    attempts: list[str] = []
    credentials_seen: list[tuple[str, str]] = []
    refreshes: list[str] = []
    challenged = asyncio.Event()

    async def credentials(context: Any) -> dict[str, str]:
        credentials_seen.append((context.transport, context.url))
        return {"Authorization": f"Bearer {len(refreshes)}"}

    async def expire(context: Any) -> None:
        refreshes.append(context.url)

    async def guard(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            ws = WebSocket(scope, receive, send)
            attempts.append(ws.headers["authorization"])
            if attempts[-1] == "Bearer 0":
                if len(attempts) == 2:
                    challenged.set()
                await challenged.wait()
                await ws.send_denial_response(Response(status_code=401))
                return
        await mixed(scope, receive, send)

    auth = sdk.ClientAuth(get_credentials=credentials, on_credentials_expired=expire)
    async with (
        asyncio.timeout(10),
        serve(guard) as base,
        sdk.Service(base, auth=auth) as api,
    ):

        async def message() -> str:
            async with api.sessions.chat(room="main") as socket:
                return await socket.receive()

        async def frame() -> bytes:
            async with api.screen.snapshots(room="main") as frames:
                return await frames.receive()

        assert await asyncio.gather(message(), frame()) == ["main", b"main"]
        assert attempts == ["Bearer 0", "Bearer 0", "Bearer 1", "Bearer 1"]
        assert len(refreshes) == 1
        assert sorted(credentials_seen) == sorted(
            [
                ("websocket", f"{base}/sessions/main"),
                ("websocket", f"{base}/snapshots/main"),
            ]
            * 2
        )


def test_websocket_only_sdk_can_be_imported_without_an_http_library(
    tmp_path: Path,
) -> None:
    package = "ws_only_client"
    config = _project(
        tmp_path,
        "tests.fixtures.app_sdk_sessions:app",
        package,
        'transports = ["websocket"]',
    )
    generate(load_config(config))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.modules['httpx']=sys.modules['httpx2']=None; from ws_only_client import Service,ClientAuth",
        ],
        cwd=tmp_path / "clients",
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "clients" / package / "http.py").exists()


@pytest.mark.parametrize(("renewed", "attempts"), [(False, 1), (None, 2)])
async def test_socket_renewal_can_be_declined_and_only_retries_the_handshake_once(
    tmp_path: Path, renewed: bool | None, attempts: int
) -> None:
    package = f"declined_socket_{attempts}"
    config = _project(
        tmp_path,
        "tests.fixtures.app_sdk_sockets:app",
        package,
        'transports = ["websocket"]',
    )
    generate(load_config(config))
    sdk = _import(tmp_path, package)
    opened: list[str] = []
    expired: list[str] = []

    async def reject(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            opened.append(scope["path"])
            await WebSocket(scope, receive, send).send_denial_response(
                Response(status_code=401)
            )
            return
        await sockets(scope, receive, send)

    async def renew(context: Any) -> bool | None:
        expired.append(context.transport)
        return renewed

    auth = sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(10),
        serve(reject) as base,
        sdk.Service(base, auth=auth) as api,
    ):
        with pytest.raises(sdk.WebSocketConnectError) as raised:
            async with api.sessions.chat(room="main"):
                pytest.fail("the server rejected every handshake")
        assert raised.value.status == 401
        assert raised.value.renewal == ("declined" if renewed is False else None)
        assert expired == ["websocket"]
        assert opened == ["/sessions/main"] * attempts


async def test_declined_http_renewal_preserves_the_original_denial(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path,
        "examples.canonical_errors.app:create_app",
        "denied_client",
        'transports = ["http"]',
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "denied_client")
    attempts: list[str] = []
    renewals: list[str] = []

    async def reject(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request.method)
        return httpx2.Response(401, text="Access denied")

    async def decline(context: Any) -> bool:
        renewals.append(context.transport)
        return False

    auth = sdk.ClientAuth(on_credentials_expired=decline)
    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(reject)) as http,
        sdk.Service("https://example.test", auth=auth, http_client=http) as api,
    ):
        with pytest.raises(sdk.HttpError) as raised:
            await api.projects.get(project_id=1)
        assert raised.value.status == 401
        assert raised.value.response.text == "Access denied"
        assert raised.value.renewal == "declined"
        assert attempts == ["GET"]
        assert renewals == ["http"]


@pytest.fixture(scope="module")
def retry_sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    return _http_sdk(tmp_path_factory.mktemp("retry"), retry_app, "retry_client")


@pytest.mark.parametrize("library", ["httpx", "httpx2"])
async def test_http_retry_budget_counts_extra_sends(
    tmp_path: Path, library: str
) -> None:
    transport = importlib.import_module(library)
    sdk = _http_sdk(
        tmp_path, retry_app, f"retry_{library}", f'python-http-client = "{library}"'
    )
    bodies: list[bytes] = []
    failures: list[Exception] = []

    def send(request: Any) -> Any:
        bodies.append(request.content)
        if len(bodies) == 2:
            return transport.Response(200, json="new")
        failures.append(transport.ReadError("reset"))
        raise failures[-1]

    async with (
        transport.AsyncClient(transport=transport.MockTransport(send)) as http,
        sdk.Service("https://example.test", http_client=http, retry_attempts=2) as api,
    ):
        assert await api.tasks.rename(task_id=1, body="new") == "new"
        assert bodies == [b'"new"'] * 2
        with pytest.raises(sdk.TransportError) as exhausted:
            await api.tasks.rename(task_id=1, body="again")
        assert exhausted.value.__cause__ is failures[-1]
        assert bodies[2:] == [b'"again"'] * 3


@pytest.mark.parametrize("library", ["httpx", "httpx2"])
async def test_http_retries_disconnect_before_response(
    tmp_path: Path, library: str
) -> None:
    transport = importlib.import_module(library)
    sdk = _http_sdk(
        tmp_path,
        retry_app,
        f"disconnect_{library}",
        f'python-http-client = "{library}"',
    )
    bodies: list[bytes] = []

    async def receive(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            bodies.append(await reader.readexactly(len(b'"new"')))
            if len(bodies) == 2:
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b'Content-Length: 5\r\nConnection: close\r\n\r\n"new"'
                )
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with (
        asyncio.timeout(10),
        await asyncio.start_server(receive, "127.0.0.1", 0) as server,
        transport.AsyncClient(trust_env=False) as http,
        sdk.Service(
            f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}",
            http_client=http,
            retry_attempts=1,
        ) as api,
    ):
        assert await api.tasks.rename(task_id=1, body="new") == "new"
    assert bodies == [b'"new"', b'"new"']


async def test_http_retries_need_both_opt_ins_and_reusable_content(
    retry_sdk: ModuleType,
) -> None:
    sent: list[bytes] = []

    async def content() -> AsyncIterator[bytes]:
        yield b"once"

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.content)
        raise httpx2.ConnectError("offline")

    sdk = retry_sdk
    for invalid in (-1, 0.5, True):
        with pytest.raises(ValueError, match="retry_attempts"):
            sdk.Service("https://example.test", retry_attempts=invalid)
    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(send)) as http,
        sdk.Service("https://example.test", http_client=http) as default,
        sdk.Service("https://example.test", http_client=http, retry_attempts=2) as api,
    ):
        with pytest.raises(sdk.TransportError):
            await default.tasks.rename(task_id=1, body="new")
        with pytest.raises(sdk.TransportError):
            await api.tasks.create(body="create")
        with pytest.raises(sdk.TransportError):
            await api.tasks.upload(task_id=1, body=content())
    assert sent == [b'"new"', b'"create"', b"once"]


async def test_http_retries_stop_at_response_or_cancellation(
    retry_sdk: ModuleType,
) -> None:
    sdk = retry_sdk
    sent: list[str] = []
    started = asyncio.Event()

    async def cut() -> AsyncIterator[bytes]:
        yield b'"par'
        raise httpx2.ReadError("cut")

    replies = [
        httpx2.Response(503),
        httpx2.Response(
            409,
            headers={"content-type": "application/problem+json"},
            json={"type": "urn:busy", "code": "busy", "title": "Busy"},
        ),
        httpx2.Response(200, text="bad", headers={"content-type": "application/json"}),
        httpx2.Response(
            200, content=cut(), headers={"content-type": "application/json"}
        ),
    ]

    async def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        if replies:
            return replies.pop(0)
        if len(sent) == 5:
            raise httpx2.RemoteProtocolError("bad headers")
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(send)) as http,
        sdk.Service("https://example.test", http_client=http, retry_attempts=2) as api,
    ):
        for error in (
            sdk.HttpError,
            sdk.ProblemError,
            sdk.ProtocolError,
            sdk.TransportError,
        ):
            with pytest.raises(error):
                await api.tasks.rename(task_id=1, body="new")
        with pytest.raises(sdk.TransportError) as protocol:
            await api.tasks.rename(task_id=1, body="new")
        assert isinstance(protocol.value.__cause__, httpx2.RemoteProtocolError)
        pending = asyncio.create_task(api.tasks.rename(task_id=1, body="new"))
        await started.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    assert sent == ["PUT"] * 6


async def test_http_refresh_does_not_reset_retry_budget(retry_sdk: ModuleType) -> None:
    sdk = retry_sdk
    sent: list[str] = []
    refreshed: list[str] = []

    def send(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        if len(sent) in (1, 3):
            raise httpx2.ConnectError("offline")
        return httpx2.Response(401)

    async def renew(context: Any) -> None:
        refreshed.append(context.transport)

    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(send)) as http,
        sdk.Service(
            "https://example.test",
            http_client=http,
            retry_attempts=1,
            auth=sdk.ClientAuth(on_credentials_expired=renew),
        ) as api,
    ):
        with pytest.raises(sdk.TransportError):
            await api.tasks.read(task_id=1)
        assert sent == ["GET"] * 3
        with pytest.raises(sdk.HttpError) as denied:
            await api.tasks.rename(task_id=1, body="new")
        assert denied.value.status == 401
    assert sent == ["GET", "GET", "GET", "PUT"]
    assert refreshed == ["http", "http"]


_WOKEN_BY_FAILING_REFRESH = """
import asyncio
import faulthandler

import httpx2
from auth_refresh_client import ClientAuth, Service, TransportError

faulthandler.dump_traceback_later(15, exit=True)


async def main() -> None:
    woken = asyncio.Event()

    async def renew(context: object) -> None:
        woken.set()
        raise OSError("refresh")

    async def events() -> None:
        await woken.wait()
        async for _ in api.projects.events(project_id=2):
            pass

    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda request: httpx2.Response(401))
        ) as http,
        Service(
            "https://example.test",
            http_client=http,
            auth=ClientAuth(on_credentials_expired=renew),
        ) as api,
    ):
        waiting = asyncio.create_task(events())
        await asyncio.sleep(0)
        for call in (api.projects.get(project_id=1), waiting):
            try:
                await call
            except TransportError as error:
                print(error.renewal, error.__cause__)


asyncio.run(main())
"""


async def test_python_sdk_never_replays_a_write(tmp_path: Path) -> None:
    config = _project(tmp_path, package="write_client")
    generate(load_config(config))
    sdk = _import(tmp_path, "write_client")
    server = create_app()
    received: list[bytes] = []
    expired = asyncio.Event()

    @server.put("/data")
    async def reject(request: Request) -> Response:
        received.append(await request.body())
        return Response(status_code=401)

    async def refresh(context: object) -> None:
        expired.set()

    auth = sdk.ClientAuth(on_credentials_expired=refresh)
    async with (
        asyncio.timeout(15),
        serve(server) as base,
        sdk.Service(base.replace("ws://", "http://"), auth=auth) as api,
    ):
        with pytest.raises(sdk.HttpError) as failure:
            await api.send_data(body=b"once")
        assert failure.value.status == 401
        assert failure.value.renewal == "renewed"
        assert failure.value.__cause__ is None
        assert expired.is_set()
        assert received == [b"once"]


async def test_one_python_feature_shares_http_sse_and_websocket(tmp_path: Path) -> None:
    config = _project(
        tmp_path, "examples.canonical_errors.app:create_app", "projects_client", ""
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "projects_client")
    feature = sdk.projects
    assert "projects" in sdk.__all__
    assert "Project" not in sdk.__all__
    assert set(feature.__all__) >= {
        "ProjectsClient",
        "Project",
        "ProjectEvent",
        "ProjectMissingError",
        "GetErrors",
    }
    assert feature.Project.__module__ == "projects_client.projects.models"
    assert feature.ProjectEvent.__module__ == "projects_client.projects.events"
    assert feature.ProjectMissingError.__module__ == "projects_client.projects.errors"
    assert feature.ProjectMissingError.problem_type.endswith("/project_missing")
    async with (
        asyncio.timeout(15),
        serve(create_app()) as base,
        httpx2.AsyncClient() as http,
        sdk.Service(base.replace("ws://", "http://"), http_client=http) as api,
    ):
        project = await api.projects.get(project_id=1)
        assert isinstance(project, sdk.projects.Project)
        events = [event async for event in api.projects.events(project_id=project.id)]
        assert events == [sdk.projects.ProjectEvent(sequence=1)]
        assert await api.projects.cancel(project_id=project.id) is None
        with pytest.raises(sdk.projects.GetErrors):
            await api.projects.get(project_id=0)
        with pytest.raises(sdk.projects.EventsErrors):
            await anext(api.projects.events(project_id=0))
        with pytest.raises(sdk.projects.CancelErrors) as websocket:
            await api.projects.cancel(project_id=0)
        assert websocket.value.code == websocket.value.problem.code == "project_missing"
        assert isinstance(websocket.value, sdk.projects.WebSocketProjectMissingError)
        assert websocket.value.status is None
        assert isinstance(websocket.value.numeric_code, int)
        assert issubclass(sdk.EventStreamParseError, sdk.EventStreamError)
        assert issubclass(sdk.WebSocketRequestTimeoutError, sdk.WebSocketError)
        failure = sdk.WebSocketConnectionLostError(
            sent=True, close_code=1008, reason="project_missing"
        )
        assert (failure.code, failure.close_code) == ("project_missing", 1008)
        remote = sdk.WebSocketRemoteError(
            -32602,
            "validation_error",
            "Invalid parameters",
            {
                "issues": [
                    {
                        "path": ["params", "id"],
                        "message": "Expected an integer",
                        "code": "invalid_integer",
                    }
                ]
            },
        )
        assert remote.numeric_code == -32602
        assert remote.issues[0].path == ["params", "id"]
        with pytest.raises(sdk.projects.EventsErrors) as stream:
            async for _ in api.projects.events(project_id=2):
                pass
        assert stream.value.code == "project_missing"
        assert isinstance(
            stream.value.problem, sdk.projects.ProjectMissingProblemEmbedded
        )
        pending = api.projects.events(project_id=1)
        await api.aclose()
        with pytest.raises(RuntimeError, match="closed"):
            await anext(pending)
        assert not http.is_closed
    with pytest.raises(RuntimeError, match="closed"):
        await api.projects.get(project_id=1)


async def test_operation_error_tuples_catch_only_declared_classes(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path, "tests.fixtures.app_sdk_problems:app", "problem_sdk", ""
    )
    generate(load_config(config))
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )
    sdk = _import(tmp_path, "problem_sdk")
    assert not hasattr(sdk, "HealthErrors")
    assert sdk.HistoryErrors == (sdk.TaskLockedError, sdk.TaskMissingError)
    assert sdk.tasks.GetErrors == (sdk.tasks.LoginRequiredError, sdk.TaskMissingError)
    assert set(sdk.tasks.DeleteErrors) == {*sdk.tasks.GetErrors, sdk.TaskLockedError}
    async with (
        asyncio.timeout(15),
        serve(problem_app) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        with pytest.raises(sdk.tasks.GetErrors) as login:
            await api.tasks.get(task_id=42)
        assert isinstance(login.value, sdk.tasks.LoginRequiredError)
        headers = {"authorization": "test"}
        with pytest.raises(sdk.tasks.GetErrors) as missing:
            await api.tasks.get(task_id=42, headers=headers)
        assert missing.value.problem.task_id == 42
        with pytest.raises(sdk.tasks.DeleteErrors) as locked:
            await api.tasks.delete(task_id=1, headers=headers)
        assert not isinstance(locked.value, sdk.tasks.GetErrors)
        with pytest.raises(sdk.tasks.ChangesErrors) as stream:
            async with api.tasks.changes(task_id=1) as changes:
                await anext(changes)
        assert isinstance(stream.value, sdk.tasks.WebSocketLoginRequiredError)


def test_python_error_tuples_follow_filters_and_aliases(tmp_path: Path) -> None:
    config = _project(
        tmp_path,
        "tests.fixtures.app_sdk_problems:app",
        "filtered_tasks",
        'transports = ["http"]\ninclude-operations = ["tasks.get"]\n'
        'operation-names = {"http:tasks.get" = "get_task"}\n'
        'model-names = {TaskMissingProblem = "MissingProblem"}',
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "filtered_tasks")
    assert sdk.GetTaskErrors == (sdk.LoginRequiredError, sdk.MissingError)
    assert not hasattr(sdk, "DeleteErrors")
    assert not hasattr(sdk, "GetErrors")
    assert not hasattr(sdk, "TasksChangesErrors")


def test_python_narrows_operation_errors(tmp_path: Path) -> None:
    config = _project(tmp_path, "tests.fixtures.app_sdk_problems:app", "tasks_sdk", "")
    generate(load_config(config))
    checked = _type_check(
        tmp_path / "clients",
        """from typing import assert_type
from tasks_sdk import Service, TaskMissingError, TaskLockedError
from tasks_sdk.tasks import GetErrors, DeleteErrors, LoginRequiredError

async def use(api: Service) -> None:
    try:
        await api.tasks.get(task_id=1)
    except GetErrors as error:
        assert_type(error, TaskMissingError | LoginRequiredError)
        if isinstance(error, TaskMissingError):
            assert_type(error.problem.task_id, int)
        else:
            assert_type(error, LoginRequiredError)
    try:
        await api.tasks.delete(task_id=1)
    except DeleteErrors as error:
        assert_type(error, TaskMissingError | LoginRequiredError | TaskLockedError)
""",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_python_consumer_sees_concrete_types_across_transports(tmp_path: Path) -> None:
    config = _project(
        tmp_path, "examples.canonical_errors.app:create_app", "acme.projects_client", ""
    )
    generate(load_config(config))
    checked = _type_check(
        tmp_path / "clients",
        """from typing import Literal, assert_type
from acme.projects_client import Service
from acme.projects_client.projects import Project, ProjectEvent, RequestValidationError

async def use(api: Service) -> None:
    try:
        assert_type(await api.projects.get(project_id=1), Project)
        async for event in api.projects.events(project_id=1):
            assert_type(event, ProjectEvent)
        assert_type(await api.projects.cancel(project_id=1), None)
    except RequestValidationError as error:
        assert_type(error.problem.issues[0].message, str)
        assert_type(error.renewal, Literal["declined", "rejected", "renewed", "failed"] | None)
""",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_session_and_adapter_types_reach_the_python_consumer(tmp_path: Path) -> None:
    config = _project(
        tmp_path,
        "tests.fixtures.app_sdk_sessions:app",
        "shell_sdk",
        'transports = ["websocket"]',
    )
    generate(load_config(config))
    checked = _type_check(
        tmp_path / "clients",
        """from typing import assert_type
from shell_sdk import Service, ClientTransport, WebSocketAdapter

async def use(transport: ClientTransport) -> None:
    adapter = WebSocketAdapter(transports=transport)
    async with Service("https://unused.test", websocket=adapter) as api:
        assert_type(await api.ping(), str)
        async with api.terminal.connect() as session:
            assert_type(await session.write(data="hello"), str)
""",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_python_socket_urls_type_their_query_inputs(tmp_path: Path) -> None:
    config = _project(tmp_path, "tests.fixtures.app_sdk_sockets:app", "chat_urls", "")
    generate(load_config(config))
    checked = _type_check(
        tmp_path / "clients",
        """from typing import assert_type
from chat_urls import Service
from chat_urls.sessions import Tone

def use(api: Service) -> None:
    url = api.sessions.chat_url(room="lobby", loud=True, tone=Tone("asking"))
    assert_type(url, str)
    api.sessions.chat_url(room="lobby", tone="unknown")
""",
    )
    assert checked.returncode == 1
    assert "Found 1 diagnostic" in checked.stdout, checked.stdout


async def test_url_variables_are_typed_and_sent_like_http_parameters(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path, "tests.fixtures.app_sdk_variables:app", "variables_sdk", ""
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "variables_sdk")
    paths: list[str] = []

    async def recorded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            paths.append(scope["raw_path"].decode().rpartition("/")[0])
        await variables(scope, receive, send)

    task = {
        "task_id": 4,
        "ratio": 1.5,
        "owner": UUID(int=7),
        "day": "2026-12-25",
        "at": datetime(2026, 12, 25, 9, 30, tzinfo=UTC),
        "mode": sdk.tasks.Mode("wide open!"),
        "size": "s",
        "label": "a?#b (1)",
    }
    project = {"project_id": 42, "owner": task["owner"], "at": task["at"]}
    async with (
        asyncio.timeout(15),
        serve(recorded) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        details = await api.tasks.details(**task)
        async with api.tasks.preview(**task) as frames:
            assert await frames.receive() == details.encode()
        async with api.tasks.chat(**task, theme=sdk.tasks.Theme("light")) as socket:
            assert await socket.receive() == details
        assert len(set(paths)) == 1
        assert api.tasks.chat_url(**task) == f"{base}{paths[0]}/chat"
        async with (
            api.board.connect(project_id=7, layout=sdk.board.Layout("grid")) as session,
            api.projects.connect(**project) as opened,
        ):
            assert await session.describe() == "(7, <Layout.GRID: 'grid'>)"
            assert await opened.rename(title="t") == "43 7 2026-12-25T09:30:00+00:00: t"


def test_python_consumer_passes_declared_url_variable_types(tmp_path: Path) -> None:
    config = _project(
        tmp_path, "tests.fixtures.app_sdk_variables:app", "typed_variables", ""
    )
    generate(load_config(config))
    checked = _type_check(
        tmp_path / "clients",
        """from datetime import datetime
from uuid import UUID
from typed_variables import Service
from typed_variables.tasks import Mode, Theme
from typed_variables.board import Layout

def use(api: Service, owner: UUID, at: datetime, mode: Mode, theme: Theme) -> None:
    for call in (api.tasks.chat, api.tasks.chat_url, api.tasks.preview):
        call(
            task_id=4, ratio=1.5, owner=owner, day="2026-12-25", at=at,
            mode=mode, size="s", label="x", theme=theme,
        )
    api.tasks.chat_url(
        task_id="4", ratio=1.5, owner=owner, day="2026-12-25", at=at,
        mode=mode, size="s", label="x",
    )
    api.board.connect(project_id=7, layout=Layout("grid"))
    api.projects.connect(project_id=42, owner=owner, at=at)
    api.projects.connect(project_id="42", owner=owner, at=at)
""",
    )
    assert checked.returncode == 1
    assert "Found 2 diagnostics" in checked.stdout, checked.stdout


async def test_socket_only_python_sdk_uses_the_app_base_url(tmp_path: Path) -> None:
    config = _project(tmp_path, "tests.fixtures.app_sdk_sockets:app", "chat_client", "")
    generate(load_config(config))
    sdk = _import(tmp_path, "chat_client")
    async with (
        asyncio.timeout(15),
        serve(sockets) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
        api.sessions.chat(room="lobby") as socket,
    ):
        assert await socket.receive() == "lobby"
        await socket.send("hello")
        assert await socket.receive() == "hello"
        url = api.sessions.chat_url(room="a?#b")
        assert url == f"{base}/sessions/a%3F%23b"
        async with connect(url, subprotocols=[Subprotocol("demo.v1")]) as own:
            assert await own.recv() == "a?#b"
        with pytest.raises(TypeError):
            api.sessions.chat()
        with pytest.raises(TypeError):
            api.sessions.chat(room="lobby", base_url="ws://other")
        async with api.sessions.chat(room="a?#b", loud=True) as other:
            assert await other.receive() == "A?#B"
        async with connect(
            api.sessions.chat_url(room="lobby", loud=True, tone="asking"),
            subprotocols=[Subprotocol("demo.v1")],
        ) as loud:
            assert await loud.recv() == "LOBBY?"


@pytest.mark.asyncio
async def test_mixed_dedicated_transports_without_websocket(tmp_path: Path) -> None:
    package = "dedicated_transports_sdk"
    config = _project(tmp_path, "tests.fixtures.app_sdk_sockets:mixed", package, "")
    generate(load_config(config))
    sdk = _import(tmp_path, package)
    async with (
        asyncio.timeout(15),
        serve(mixed) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
        api.sessions.chat(room="lobby") as socket,
        api.screen.snapshots(room="a?#b") as frames,
    ):
        assert await socket.receive() == "lobby"
        assert await frames.receive() == b"a?#b"
        assert await frames.receive() == b"jpeg"
        async with api.screen.snapshots(
            room="lobby", mode="png", frame_tag=["a&b", "c"], max_width=80, class_="old"
        ) as tagged:
            assert [frame async for frame in tagged] == [
                b"lobby",
                b"png,a&b,c",
                b"80,old",
            ]


@pytest.mark.asyncio
async def test_dedicated_websocket_sessions_are_scoped_to_the_python_client(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path, "tests.fixtures.app_sdk_sessions:app", "terminal_client", ""
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "terminal_client")
    opened: list[str] = []

    async def counted(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            opened.append(scope["path"])
        await sessions(scope, receive, send)

    async with (
        asyncio.timeout(15),
        serve(counted) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        assert await api.health() == "available"
        assert await api.jobs.signal() == "ready"
        assert [item.data async for item in api.ticks()] == ["tick"]
        assert not hasattr(api, "service")
        assert not hasattr(api, "websocket")
        assert not opened
        assert await api.ping() == "pong"
        assert await api.terminal.history() == ["ls"]
        assert await api.jobs.list() == ["build"]
        async with api.jobs.updates(prefix="next:") as updates:
            assert await anext(updates) == sdk.Chunk(data="next:build")
        assert not hasattr(api.terminal, "write")
        async with api.terminal.connect() as session:
            assert await session.write(data="hello") == "hello"
            assert opened == ["/ws", "/terminal"]
            async with session.output() as output:
                assert await anext(output) == sdk.Chunk(data="$ ")
            assert await session.tabs.count() == 1
            async with api.terminal.connect() as second:
                assert not hasattr(second, "close")
                await second.aclose()
                await second.aclose()
                assert second.closed.done()
            assert await session.write(data="again") == "again"
            await api.aclose()
            assert session.closed.done()


def test_python_sdk_cli_diff_is_read_only_and_offline_regeneration_preserves_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _project(tmp_path)
    args = ["--config", str(config)]
    assert main(args) == 0
    contract = tmp_path / "contracts/openapi.json"
    original = contract.read_bytes()
    problem = json.loads(original)["components"]["schemas"]["RequestValidationProblem"]
    assert "detail" not in problem["required"] and "instance" not in problem["required"]
    package = tmp_path / "clients/transfer_client"
    handwritten = package / "custom.py"
    handwritten.write_text("# keep\n", encoding="utf-8")
    client = package / "client.py"
    generated = client.read_bytes()
    client.write_bytes(b"# drift\n")
    assert main([*args, "--check", "--diff"]) == 1
    assert "-# drift" in capsys.readouterr().out
    assert client.read_bytes() == b"# drift\n"
    assert main([*args, "--offline"]) == 0
    assert client.read_bytes() == generated
    assert contract.read_bytes() == original
    assert handwritten.read_bytes().strip() == b"# keep"
    assert main([*args, "--check", "--diff"]) == 0


def test_python_sdk_adopts_the_manifest_next_to_its_package(tmp_path: Path) -> None:
    config = load_config(_project(tmp_path))
    generate(config)
    manifest = tmp_path / "clients/transfer_client/.canon-app-sdk.json"
    previous = tmp_path / "clients/.canon-app-sdk.json"
    stale = tmp_path / "clients/transfer_client/stale.py"
    stale.write_text("", encoding="utf-8")
    owned = json.loads(manifest.read_bytes())
    owned["files"] = [
        ".canon-app-sdk.json",
        "transfer_client/stale.py",
        *(name for name in owned["files"] if not name.endswith(".json")),
    ]
    previous.write_text(json.dumps(owned), encoding="utf-8")
    manifest.unlink()

    generate(config, offline=True)

    assert manifest.is_file()
    assert not previous.exists() and not stale.exists()
    assert generate(config, offline=True, check=True)[1].status == "current"


@pytest.mark.parametrize("package", ["other_client", "transfer_client/nested"])
def test_python_sdk_leaves_the_manifest_of_another_package(
    tmp_path: Path, package: str
) -> None:
    config = load_config(_project(tmp_path))
    foreign = tmp_path / "clients" / package / "__init__.py"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("", encoding="utf-8")
    previous = tmp_path / "clients/.canon-app-sdk.json"
    owned = json.dumps({"files": [".canon-app-sdk.json", f"{package}/__init__.py"]})
    previous.write_text(owned, encoding="utf-8")

    generate(config)

    assert foreign.is_file()
    assert previous.read_text(encoding="utf-8") == owned
    assert (tmp_path / "clients/transfer_client/.canon-app-sdk.json").is_file()
    assert generate(config, offline=True, check=True)[1].status == "current"


def test_python_namespace_collision_names_the_target_and_working_alias(
    tmp_path: Path,
) -> None:
    class Task(BaseModel):
        id: int

    router = Router(requires=public_access, namespace="task")

    @router.ws.method()
    async def latest() -> Task:
        return Task(id=1)

    server = Composition(
        websocket=CanonWebSocket(requires=public_access),
        features=[Feature(name="tasks", routers=[router])],
    ).build(FastAPI())
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    for kind, document in export_contracts(server).documents.items():
        (contracts / f"{kind}.json").write_text(json.dumps(document), "utf-8")
    config = _project(tmp_path, package="tasks_client", settings="")
    with pytest.raises(CanonError) as failed:
        generate(load_config(config), offline=True)
    message = str(failed.value)
    assert "Task" in message and "task" in message
    assert "codegen.targets.sdk.model-names" in message
    settings = '[codegen.targets.sdk.model-names]\nTask = "TaskModel"'
    config = _project(tmp_path, package="tasks_client", settings=settings)
    generate(load_config(config), offline=True)
    assert _import(tmp_path, "tasks_client").task.TaskModel(id=1).id == 1


def test_websocket_enum_default_is_a_member_even_when_declared_later(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path, "examples.canonical_errors.app:create_app", "buttons_client", ""
    )
    generate(load_config(config))
    path = tmp_path / "contracts/openrpc.json"
    document = json.loads(path.read_bytes())
    schemas = document["components"]["schemas"]
    schemas["Side"] = {"type": "string", "enum": ["left", "right"]}
    schemas["ProjectsCancelParams"]["properties"]["button"] = {
        "$ref": "#/components/schemas/Side",
        "default": "left",
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    generate(load_config(config), offline=True)
    sdk = _import(tmp_path, "buttons_client")
    params = sdk.projects.ProjectsCancelParams(project_id=1)
    assert params.button is sdk.projects.Side("left")


def test_nested_schema_reuses_only_an_identical_declaration(tmp_path: Path) -> None:
    config = _project(tmp_path, package="mandates_client", settings="")
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    schema = {"type": "string", "enum": ["manual", "automatic"]}
    first = "#/components/schemas/ActivationReason"
    nested = "#/components/schemas/Conflict/$defs/ActivationReason"
    conflict = {
        "type": "object",
        "$defs": {"ActivationReason": schema},
        "properties": {
            "expected": {"$ref": first},
            "actual": {"$ref": nested},
            "details": {"$ref": "#/components/schemas/JsonValue"},
        },
        "required": ["expected", "actual", "details"],
    }
    response = {"schema": {"$ref": "#/components/schemas/Conflict"}}
    operation = {
        "operationId": "mandates.conflict",
        "responses": {
            "200": {"description": "OK", "content": {"application/json": response}}
        },
    }
    document = {
        "openapi": "3.1.0",
        "info": {"title": "SDK test", "version": "1"},
        "paths": {"/conflict": {"get": operation}},
        "components": {
            "schemas": {
                "Conflict": conflict,
                "ActivationReason": schema,
                "JsonValue": {},
            }
        },
    }
    contract = contracts / "openapi.json"
    contract.write_text(json.dumps(document), encoding="utf-8")
    generate(load_config(config), offline=True)
    sdk = _import(tmp_path, "mandates_client")
    data = {"expected": "manual", "actual": "manual", "details": [None, {"ok": True}]}
    result = sdk.mandates.Conflict.model_validate(data)
    assert result.expected is result.actual
    assert result.details == data["details"]
    conflict["$defs"] = {"ActivationReason": {"type": "integer"}}
    contract.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CanonError, match="collision") as failure:
        generate(load_config(config), offline=True)
    assert first in str(failure.value) and nested in str(failure.value)


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ('include-tags = ["missing"]', "Unknown include-tags"),
        ('include-operations = ["missing"]', "Unknown or excluded include-operations"),
        ('operation-names = {"http:files.download" = "send_data"}', "collision"),
    ],
)
def test_invalid_python_selection_fails_before_writing(
    tmp_path: Path, setting: str, message: str
) -> None:
    config = _project(tmp_path, settings=setting)
    with pytest.raises(CanonError, match=message):
        generate(load_config(config))
    assert not (tmp_path / "clients").exists()


def _type_check(root: Path, source: str) -> subprocess.CompletedProcess[str]:
    (root / "consumer.py").write_text(source, encoding="utf-8")
    (root / "ty.toml").write_text(
        '[environment]\npython-version = "3.12"\n', encoding="utf-8"
    )
    return subprocess.run(
        [sys.executable, "-m", "ty", "check", "--python", sys.executable],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _http_sdk(
    root: Path, server: FastAPI, package: str, settings: str = ""
) -> ModuleType:
    config = _project(root, package=package, settings=settings)
    contracts = root / "contracts"
    contracts.mkdir()
    (contracts / "openapi.json").write_text(json.dumps(server.openapi()), "utf-8")
    generate(load_config(config), offline=True)
    return _import(root, package)


def _project(
    root: Path,
    source: str = "tests.fixtures.python_sdk:app",
    package: str = "transfer_client",
    settings: str = 'include-tags = ["public"]',
) -> Path:
    config = root / "fastapi-canon.toml"
    config.write_text(
        f'''[codegen]
version = 2
app = "{source}"

[codegen.targets.sdk]
generator = "app-sdk"
language = "python"
output = "clients"
package = "{package}"
client-name = "Service"
{settings}
''',
        encoding="utf-8",
    )
    return config


def test_python_target_has_the_same_http_default_as_toml(tmp_path: Path) -> None:
    (configured,) = load_config(_project(tmp_path)).targets
    direct = TargetConfig(name="sdk", language="python")
    assert configured.http_client == direct.http_client == "httpx2"
    assert (
        TargetConfig(name="sdk", language="python", http_client="httpx").http_client
        == "httpx"
    )


def _import(root: Path, name: str) -> ModuleType:
    sys.path.insert(0, str(root / "clients"))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.pop(0)


async def test_feature_dependency_errors_have_a_generated_python_class(
    tmp_path: Path,
) -> None:
    name = "feature_errors_client"
    config = _project(tmp_path, "tests.fixtures.feature_errors:create_app", name, "")
    generate(load_config(config))
    sdk = _import(tmp_path, name)
    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=feature_app())) as http,
        sdk.Service("https://example.test", http_client=http) as api,
    ):
        with pytest.raises(sdk.jobs.MissingError) as failure:
            await api.jobs.read()
        assert failure.value.status == 404


@pytest.mark.parametrize("transport", ["http", "sse", "both"])
async def test_http_problem_class_and_response_status_are_shared(
    tmp_path: Path, transport: str
) -> None:
    name = f"parity_{transport}"
    settings = f'transports = ["{transport}"]' if transport != "both" else ""
    config = _project(
        tmp_path, "examples.canonical_errors.app:create_app", name, settings
    )
    generate(load_config(config))
    sdk = _import(tmp_path, name)
    problem = {
        "type": "https://api.example.com/problems/project_missing",
        "title": "Project missing",
        "code": "project_missing",
        "replacement": None,
    }
    replies: list[httpx2.Response] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        return replies.pop()

    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        sdk.Service("https://example.test", http_client=http) as api,
    ):
        for body, media, kind, code in [
            (
                problem,
                "application/problem+json",
                sdk.projects.ProjectMissingError,
                "project_missing",
            ),
            (
                {**problem, "status": 404},
                "application/problem+json",
                sdk.projects.ProjectMissingError,
                "project_missing",
            ),
            (
                {**problem, "type": "urn:unknown"},
                "application/problem+json",
                sdk.ProblemError,
                "project_missing",
            ),
            (
                {**problem, "code": "other"},
                "application/problem+json",
                sdk.ProtocolError,
                "protocol_error",
            ),
            (
                {**problem, "status": 410},
                "application/problem+json",
                sdk.ProtocolError,
                "protocol_error",
            ),
            (
                {"code": 42},
                "application/problem+json",
                sdk.ProtocolError,
                "protocol_error",
            ),
            (problem, "application/json", sdk.HttpError, "http_404"),
        ]:
            for operation in ["http", "sse"] if transport == "both" else [transport]:
                replies.append(
                    httpx2.Response(404, json=body, headers={"content-type": media})
                )
                with pytest.raises(kind) as caught:
                    if operation == "http":
                        await api.projects.get(project_id=0)
                    else:
                        await anext(api.projects.events(project_id=0))
                assert (caught.value.status, caught.value.code) == (404, code)
                if isinstance(caught.value, sdk.ProblemError):
                    assert caught.value.problem.status == 404
    assert replies == []
    assert issubclass(sdk.projects.ProjectMissingError, sdk.ProblemError)


async def test_null_results_are_none_on_every_transport(tmp_path: Path) -> None:
    name = "empty_client"
    config = _project(tmp_path, "tests.fixtures.app_sdk_empty:app", name, "")
    generate(load_config(config))
    sdk = _import(tmp_path, name)
    received.clear()
    async with (
        asyncio.timeout(15),
        serve(jobs) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        results = [
            await api.jobs.start(),
            await api.jobs.upload(body=b"bytes"),
            await api.jobs.resume(),
            await api.jobs.cancel(),
            await api.jobs.stop(),
        ]
        operations = [
            api.jobs.start,
            api.jobs.upload,
            api.jobs.resume,
            api.jobs.cancel,
            api.jobs.stop,
        ]
        assert [get_type_hints(call)["return"] for call in operations] == [
            type(None)
        ] * 5
    assert results == [None] * 5
    assert received == ["start", "bytes", "resume", "cancel", "stop"]


async def test_http_statuses_share_the_blank_problem_type(tmp_path: Path) -> None:
    name = "statuses_client"
    config = _project(tmp_path, "tests.fixtures.http_statuses:app", name, "")
    generate(load_config(config))
    sdk = _import(tmp_path, name)
    problem = {"type": "about:blank", "title": "Forbidden", "code": "http_401"}
    malformed = httpx2.MockTransport(
        lambda _: httpx2.Response(
            403, json=problem, headers={"content-type": "application/problem+json"}
        )
    )
    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=reports)) as http,
        httpx2.AsyncClient(transport=malformed) as broken,
        sdk.Service("https://example.test", http_client=http) as api,
        sdk.Service("https://example.test", http_client=broken) as other,
    ):
        for client, status, kind, code in [
            (api, 401, sdk.reports.Http401Error, "http_401"),
            (api, 403, sdk.reports.Http403Error, "http_403"),
            (api, 404, sdk.reports.ReportMissingError, "report_missing"),
            (api, 409, sdk.ProblemError, "http_409"),
            (api, 413, sdk.reports.Http413Error, "http_413"),
            (other, 403, sdk.ProtocolError, "protocol_error"),
        ]:
            for call in (
                client.reports.get(status=status),
                anext(client.reports.events(status=status)),
            ):
                with pytest.raises(sdk.ApiError) as caught:
                    await call
                assert type(caught.value) is kind
                assert (caught.value.status, caught.value.code) == (status, code)


@pytest.fixture(scope="module")
def auth_sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    root = tmp_path_factory.mktemp("auth")
    name = "auth_refresh_client"
    config = _project(
        root,
        "examples.canonical_errors.app:create_app",
        name,
        "",
    )
    generate(load_config(config))
    return _import(root, name)


@pytest.mark.parametrize(
    ("renewal_status", "expected", "order"),
    [
        pytest.param(200, 1, [1, 2, 1, 3], id="refreshed"),
        pytest.param(401, 401, [1, 2, 3], id="declined"),
    ],
)
async def test_refresh_can_call_the_same_client_once(
    auth_sdk: ModuleType, renewal_status: int, expected: int, order: list[int]
) -> None:
    attempts: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx2.Response(401)
        if request.url.path == "/projects/2":
            return httpx2.Response(renewal_status, json={"id": 2})
        return httpx2.Response(200, json={"id": 1})

    async def renew(context: Any) -> bool:
        assert context.url.endswith("/1")
        try:
            await asyncio.create_task(api.projects.get(project_id=2))
        except auth_sdk.HttpError as error:
            assert error.status == 401
            return False
        return True

    auth = auth_sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        auth_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        try:
            result = (await api.projects.get(project_id=1)).id
        except auth_sdk.HttpError as failure:
            result = failure.status
        assert result == expected
        assert (await api.projects.get(project_id=3)).id == 1
    assert attempts == [f"/projects/{project}" for project in order]


async def test_shutdown_during_refresh_reports_closed_to_requests(
    auth_sdk: ModuleType,
) -> None:
    started = asyncio.Event()
    finished = asyncio.Event()

    async def renew(context: Any) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    auth = auth_sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda req: httpx2.Response(401))
        ) as http,
        auth_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        request = asyncio.create_task(api.projects.get(project_id=1))
        await started.wait()
        waiting = asyncio.create_task(api.projects.get(project_id=2))
        await asyncio.sleep(0)
        await api.aclose()
        results = await asyncio.gather(request, waiting, return_exceptions=True)
    assert finished.is_set()
    assert [type(result) for result in results] == [RuntimeError, RuntimeError]
    assert all("closed" in str(result) for result in results)


async def test_declined_refresh_only_decides_its_own_request(
    auth_sdk: ModuleType,
) -> None:
    ready = asyncio.Event()
    refreshing = asyncio.Event()
    second_denial = asyncio.Event()
    renewals: list[str] = []
    attempts: list[str] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        attempts.append(path)
        if path == "/projects/1":
            await ready.wait()
        elif attempts.count(path) == 1:
            ready.set()
            await refreshing.wait()
            second_denial.set()
        else:
            return httpx2.Response(200, json={"id": 2})
        return httpx2.Response(401, text="Access denied")

    async def renew(context: Any) -> bool:
        renewals.append(context.url)
        if context.url.endswith("/1"):
            refreshing.set()
            await second_denial.wait()
            await asyncio.sleep(0)
            return False
        return True

    auth = auth_sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        auth_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        first, second = await asyncio.gather(
            api.projects.get(project_id=1),
            api.projects.get(project_id=2),
            return_exceptions=True,
        )
    assert isinstance(first, auth_sdk.HttpError) and first.status == 401
    assert isinstance(second, auth_sdk.projects.Project) and second.id == 2
    assert renewals == [
        "https://example.test/projects/1",
        "https://example.test/projects/2",
    ]
    assert attempts.count("/projects/1") == 1 and attempts.count("/projects/2") == 2


def test_a_request_woken_by_a_failing_refresh_never_blocks_the_loop(
    auth_sdk: ModuleType, tmp_path: Path
) -> None:
    assert auth_sdk.__file__ is not None
    clients = Path(auth_sdk.__file__).parents[1]
    script = tmp_path / "woken.py"
    script.write_text(_WOKEN_BY_FAILING_REFRESH, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script)],
        env={**os.environ, "PYTHONPATH": str(clients)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["failed", "refresh", "failed", "refresh"]


async def test_credentials_read_before_a_refresh_finished_are_read_again(
    retry_sdk: ModuleType,
) -> None:
    token = "old"
    reading = asyncio.Event()
    release = asyncio.Event()
    sent: list[tuple[str, str]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append((request.method, request.headers["authorization"]))
        if sent[-1][1] == "old":
            return httpx2.Response(401)
        return httpx2.Response(200, json=1 if request.method == "GET" else "done")

    async def credentials(context: Any) -> dict[str, str]:
        current = token
        if asyncio.current_task() is write and not reading.is_set():
            reading.set()
            await release.wait()
        return {"authorization": current}

    async def renew(context: Any) -> None:
        nonlocal token
        token = "new"

    auth = retry_sdk.ClientAuth(
        get_credentials=credentials, on_credentials_expired=renew
    )
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        retry_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        write = asyncio.create_task(api.tasks.create(body="data"))
        await reading.wait()
        await api.tasks.read(task_id=1)
        release.set()
        await write
    assert sent == [("GET", "old"), ("GET", "new"), ("POST", "new")]


async def _expect_renewal_failure(
    sdk: ModuleType, call: Awaitable[object], cause: BaseException
) -> None:
    with pytest.raises(sdk.TransportError) as caught:
        await call
    error = caught.value
    assert error.code == "credentials_renewal_failed"
    assert error.status is None
    assert error.renewal == "failed"
    assert error.__cause__ is cause


async def test_a_write_in_flight_keeps_the_failed_refresh_as_its_cause(
    retry_sdk: ModuleType,
) -> None:
    denied = asyncio.Barrier(2)
    failure = OSError("refresh failed")
    sent: list[str] = []
    renewals: list[str] = []

    async def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.method)
        await denied.wait()
        return httpx2.Response(401)

    async def renew(context: Any) -> None:
        renewals.append(context.url)
        await asyncio.sleep(0)
        raise failure

    auth = retry_sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        retry_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        await asyncio.gather(
            _expect_renewal_failure(retry_sdk, api.tasks.read(task_id=1), failure),
            _expect_renewal_failure(retry_sdk, api.tasks.create(body="data"), failure),
        )
    assert sorted(sent) == ["GET", "POST"]
    assert len(renewals) == 1


@pytest.mark.parametrize(
    ("status", "kind", "renewal", "outer_status", "code"),
    [
        (401, "ProblemError", "rejected", 401, "expired"),
        (503, "TransportError", "failed", None, "credentials_renewal_failed"),
    ],
)
@pytest.mark.parametrize("transport", ["http", "sse"])
async def test_renewal_response_is_distinct_from_the_original_problem(
    auth_sdk: ModuleType,
    transport: str,
    status: int,
    kind: str,
    renewal: str,
    outer_status: int | None,
    code: str,
) -> None:
    attempts: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request.url.path)
        if request.url.path == "/projects/2":
            return httpx2.Response(status, text="refresh")
        return httpx2.Response(
            401,
            headers={"content-type": "application/problem+json"},
            json={"type": "urn:expired", "code": "expired", "title": "Expired"},
        )

    async def renew(context: Any) -> None:
        assert context.transport == transport
        await api.projects.get(project_id=2)

    auth = auth_sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        auth_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        with pytest.raises(getattr(auth_sdk, kind)) as caught:
            if transport == "http":
                await api.projects.get(project_id=1)
            else:
                await anext(api.projects.events(project_id=1))
    error = caught.value
    assert len(attempts) == 2
    assert isinstance(error.__cause__, auth_sdk.HttpError)
    assert error.__cause__.status == status
    assert error.__cause__.renewal is None
    assert (error.renewal, error.status, error.code) == (renewal, outer_status, code)


async def test_failed_refresh_reaches_waiters_before_sending(
    auth_sdk: ModuleType,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    connecting = asyncio.Event()
    failure = OSError("refresh failed")
    renewals: list[str] = []
    sent: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.url.path)
        return httpx2.Response(401)

    async def renew(context: Any) -> None:
        renewals.append(context.url)
        started.set()
        await release.wait()
        raise failure

    async def events() -> None:
        async for _ in api.projects.events(project_id=3):
            pass

    def observe(name: str, state: str, error: BaseException | None) -> None:
        if state == "connecting":
            connecting.set()

    auth = auth_sdk.ClientAuth(on_credentials_expired=renew)
    options = auth_sdk.WebSocketOptions(on_state_change=observe)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        auth_sdk.Service(
            "https://example.test", http_client=http, auth=auth, websocket=options
        ) as api,
    ):
        calls = [asyncio.create_task(api.projects.get(project_id=1))]
        await started.wait()
        calls.append(asyncio.create_task(api.projects.get(project_id=2)))
        calls.append(asyncio.create_task(events()))
        calls.append(asyncio.create_task(api.projects.cancel(project_id=4)))
        await connecting.wait()
        release.set()
        await asyncio.gather(
            *(_expect_renewal_failure(auth_sdk, call, failure) for call in calls)
        )
        assert isinstance(calls[-1].exception(), auth_sdk.WebSocketConnectError)
    assert sent == ["/projects/1"]
    assert renewals == ["https://example.test/projects/1"]


async def test_cancelling_a_request_leaves_the_shared_refresh_alive(
    auth_sdk: ModuleType,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    refreshed = asyncio.Event()

    async def renew(context: Any) -> None:
        started.set()
        await release.wait()
        await api.projects.get(project_id=3)
        refreshed.set()

    def respond(request: httpx2.Request) -> httpx2.Response:
        if not refreshed.is_set() and request.url.path != "/projects/3":
            return httpx2.Response(401)
        return httpx2.Response(200, json={"id": 2})

    auth = auth_sdk.ClientAuth(on_credentials_expired=renew)
    async with (
        asyncio.timeout(5),
        httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http,
        auth_sdk.Service("https://example.test", http_client=http, auth=auth) as api,
    ):
        waiting = asyncio.create_task(api.projects.get(project_id=1))
        await started.wait()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        release.set()
        assert (await api.projects.get(project_id=2)).id == 2
    assert refreshed.is_set()


@pytest.mark.parametrize("with_events", [False, True])
def test_http_string_enums_have_the_same_type_with_and_without_sse(
    tmp_path: Path, with_events: bool
) -> None:
    name = "project_enums_mixed" if with_events else "project_enums_http"
    config = load_config(
        _project(tmp_path, "examples.canonical_errors.app:create_app", name, "")
    )
    generate(config)
    path = tmp_path / "contracts/openapi.json"
    document = json.loads(path.read_bytes())
    if not with_events:
        del document["paths"]["/projects/{project_id}/events"]
    schemas = document["components"]["schemas"]
    schemas["ProjectStatus"] = {"type": "string", "enum": ["ready", "waiting"]}
    properties = schemas["Project"]["properties"]
    properties["status"] = {"$ref": "#/components/schemas/ProjectStatus"}
    properties["visibility"] = {"type": "string", "enum": ["public", "private"]}
    schemas["ProjectEvent"]["properties"]["project"] = {
        "$ref": "#/components/schemas/Project"
    }
    path.write_text(json.dumps(document))
    generate(config, offline=True)
    sdk = _import(tmp_path, name)
    body = {"id": 1, "status": "ready", "visibility": "public"}
    project = (
        sdk.projects.ProjectEvent(sequence=2, project=body).project
        if with_events
        else sdk.projects.Project.model_validate(body)
    )
    assert isinstance(project, sdk.projects.Project)
    assert isinstance(project.status, StrEnum)
    assert project.status is sdk.projects.ProjectStatus.READY
    assert project.visibility is sdk.projects.ProjectVisibility.PUBLIC
    assert project.model_dump(mode="json") == body


async def test_python_sdk_names_every_string_enum_value(tmp_path: Path) -> None:
    config = _project(
        tmp_path, "tests.fixtures.app_sdk_enums:app", "enum_names_client", ""
    )
    generate(load_config(config))
    sdk = _import(tmp_path, "enum_names_client")
    expected = {
        "order": {"CREATED_AT": "created_at", "CREATED_AT_1": "-created_at"},
        "reverse": {"CREATED_AT": "created_at", "CREATED_AT_1": "-created_at"},
        "operator": {"VALUE_1": "1", "VALUE_2": "<", "VALUE_3": ">"},
        "unit": {"MB": "MB", "MB_1": "mb"},
        "style": {"A_B": "a_b", "A_B_1": "a_b_1", "A_B_2": "a-b"},
        "prefix": {"VALUE": "value", "VALUE_1": ""},
        "special": {
            "CLASS_": "class",
            "CLASS__1": "-class",
            "MRO": "mro",
            "NAME": "_name_",
            "VALUE_1o": "1º",
            "SS": "ss",
            "SS_1": "ß",
            "A": "A",
            "A_1": "\uff21",
        },
    }
    async with (
        asyncio.timeout(15),
        serve(enums) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        for field, members in expected.items():
            enum = getattr(sdk.searches, f"Search{field.title()}")
            assert {member.name: member.value for member in enum} == members
            for member in enum:
                search = sdk.searches.Search(**{field: member})
                assert search.model_dump(mode="json", exclude_unset=True) == {
                    field: member.value
                }
                saved = await api.searches.run(
                    sort=sdk.searches.Sort.NAME_1, body=search
                )
                assert getattr(saved["-name"], field) is member
                stream = api.searches.events(sort=sdk.searches.Sort.NAME, body=search)
                assert [getattr(event, field) async for event in stream] == [member]
        defaults = (await api.searches.run(body=sdk.searches.Search()))["name"]
        assert defaults.order is sdk.searches.SearchOrder.CREATED_AT
        assert defaults.reverse is sdk.searches.SearchReverse.CREATED_AT_1


def test_http_field_enum_cannot_silently_adopt_a_different_stream_enum(
    tmp_path: Path,
) -> None:
    config = load_config(
        _project(tmp_path, "examples.canonical_errors.app:create_app", "enums", "")
    )
    generate(config)
    path = tmp_path / "contracts/openapi.json"
    document = json.loads(path.read_bytes())
    schemas = document["components"]["schemas"]
    schemas["Project"]["properties"]["status"] = {
        "type": "string",
        "enum": ["ready", "waiting"],
    }
    schemas["ProjectStatus"] = {"type": "string", "enum": ["sent", "received"]}
    schemas["ProjectEvent"]["properties"]["status"] = {
        "$ref": "#/components/schemas/ProjectStatus"
    }
    path.write_text(json.dumps(document))
    with pytest.raises(CanonError, match=r"collision.*ProjectStatus"):
        generate(config, offline=True)
