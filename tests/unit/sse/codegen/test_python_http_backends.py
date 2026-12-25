import importlib
import json
import subprocess
import sys

import pytest
from examples.sse.agent_runs import app
from fastapi_canon.sse.codegen import (
    ContractError,
    build_ir,
    export_schema,
    generate_python,
    write_files,
)
from tests.fixtures.generation import run_generate, save_contract
from tests.unit.sse.codegen.helpers import load_package


def test_httpx_remains_default_and_httpx2_is_explicit():
    contract = build_ir(export_schema(app))
    default = generate_python(contract)
    assert default == generate_python(contract, http_client="httpx")
    alternative = generate_python(contract, http_client="httpx2")
    for path in ("client.py", "runtime.py"):
        assert "\nimport httpx\n" in default[path]
        assert "httpx2" not in default[path]
        assert "\nimport httpx2 as httpx\n" in alternative[path]
    assert default["models.py"] == alternative["models.py"]
    with pytest.raises(ContractError, match="Unsupported Python HTTP client"):
        generate_python(contract, http_client="requests")


@pytest.mark.parametrize(
    ("backend", "default_check_status"), [("httpx", 0), ("httpx2", 1)]
)
def test_generate_selects_a_backend_and_detects_backend_drift(
    tmp_path, backend, default_check_status
):
    save_contract(tmp_path, "openapi", export_schema(app))
    default = {"generator": "sse", "language": "python", "output": "sdk"}
    selected = {**default, "python-http-client": backend}
    assert run_generate(tmp_path, {"sdk": selected}) == 0
    assert run_generate(tmp_path, {"sdk": selected}, "--check") == 0
    assert run_generate(tmp_path, {"sdk": default}, "--check") == default_check_status


def test_typescript_rejects_python_backend_option(tmp_path, capsys):
    sdk = {"generator": "sse", "output": "sdk", "python-http-client": "httpx2"}
    assert run_generate(tmp_path, {"sdk": sdk}) == 2
    assert "does not accept python-http-client" in capsys.readouterr().err
    assert not (tmp_path / "sdk").exists()


def test_client_types_accept_only_the_selected_native_family(tmp_path):
    contract = build_ir(export_schema(app))
    for backend in ("httpx", "httpx2"):
        write_files(
            tmp_path / ("sdk_" + backend),
            generate_python(contract, http_client=backend),
        )
    (tmp_path / "consumer.py").write_text(
        "import httpx\nimport httpx2\n"
        "from sdk_httpx import Client as HttpxClient\n"
        "from sdk_httpx2 import Client as Httpx2Client\n"
        "first = httpx.AsyncClient()\nsecond = httpx2.AsyncClient()\n"
        'HttpxClient("http://example.test", http_client=first)\n'
        'Httpx2Client("http://example.test", http_client=second)\n'
        'HttpxClient("http://example.test", http_client=second)\n'
        'Httpx2Client("http://example.test", http_client=first)\n',
        encoding="utf-8",
    )
    config = tmp_path / "pyrightconfig.json"
    config.write_text(
        json.dumps(
            {
                "include": ["consumer.py"],
                "typeCheckingMode": "strict",
                "pythonVersion": "3.12",
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--project",
            str(config),
            "--pythonpath",
            sys.executable,
            "--outputjson",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    diagnostics = json.loads(result.stdout)["generalDiagnostics"]
    assert {
        (error["range"]["start"]["line"], error.get("rule")) for error in diagnostics
    } == {(8, "reportArgumentType"), (9, "reportArgumentType")}, diagnostics


async def test_native_client_types_timeout_headers_models_and_ownership(http_backend):
    http, sdk = http_backend
    requests = []

    def handler(request):
        requests.append(request)
        assert request.extensions["timeout"]["read"] == 0.25
        assert request.headers["Authorization"] == "Bearer override"
        return http.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=(
                'data: {"type":"run.completed","run_id":"ok"}\n\n'
                "event: canon.complete\ndata: {}\n\n"
            ),
        )

    async with http.AsyncClient(
        transport=http.MockTransport(handler), timeout=0.25
    ) as native:
        async with sdk.Client("http://example.test", http_client=native) as client:
            events = [
                event
                async for event in client.agent_runs.stream_prompt(
                    run_id="a b",
                    body=sdk.models.RunRequest(prompt="Hello"),
                    options=sdk.RequestOptions(
                        headers={"Authorization": "Bearer override"}
                    ),
                )
            ]
            assert events[0].type is sdk.RunEventType.RUN_COMPLETED
            assert events[0].run_id == "ok"
            assert requests[0].content == b'{"prompt":"Hello"}'
            assert requests[0].url.raw_path == b"/v1/runs/a%20b/events"
        assert not native.is_closed
    async with sdk.Client("http://example.test") as owned:
        native = owned._transport.http_client
        assert isinstance(native, http.AsyncClient)
    assert native.is_closed


COMPLETED = b'data: {"type":"run.completed","run_id":"ok"}\n\n'
DENIED = b'{"detail":"denied"}'


async def stream_failure(
    http_backend,
    source,
    *,
    status=200,
    content_type="text/event-stream",
    encoding="identity",
):
    http, sdk = http_backend

    def handler(request):
        return http.Response(
            status,
            headers={"Content-Type": content_type, "Content-Encoding": encoding},
            stream=source,
        )

    async with (
        http.AsyncClient(transport=http.MockTransport(handler)) as native,
        sdk.Client("http://example.test", http_client=native) as client,
    ):
        with pytest.raises(sdk.ApiError) as raised:
            _ = [
                event async for event in client.agent_runs.stream_run_events(run_id="x")
            ]
    return raised.value


@pytest.mark.parametrize("fail", [False, True], ids=["http_error", "broken_error"])
async def test_backend_http_errors_keep_native_response_details(http_backend, fail):
    http, sdk = http_backend
    source = _chunks(http, [DENIED], fail=fail)
    error = await stream_failure(http_backend, source, status=503)
    assert isinstance(error, sdk.HttpError)
    assert error.status == 503
    assert isinstance(error.response, http.Response)
    assert error.details == {"detail": "denied"}
    assert source.closed


async def test_backend_broken_error_body_keeps_read_cause(http_backend):
    http, _ = http_backend
    error = await stream_failure(
        http_backend, _chunks(http, [DENIED], fail=True), status=503
    )
    assert isinstance(error.__cause__, http.ReadError)


async def test_backend_read_error_is_transport_failure(http_backend):
    http, sdk = http_backend
    source = _chunks(http, [COMPLETED], fail=True)
    error = await stream_failure(http_backend, source)
    assert isinstance(error, sdk.TransportError)
    assert isinstance(error.__cause__, http.ReadError)
    assert source.closed


async def test_backend_connect_error_is_transport_failure(http_backend):
    http, sdk = http_backend

    def handler(request):
        raise http.ConnectError("offline", request=request)

    async with (
        http.AsyncClient(transport=http.MockTransport(handler)) as native,
        sdk.Client("http://example.test", http_client=native) as client,
    ):
        with pytest.raises(sdk.TransportError) as raised:
            _ = [
                event async for event in client.agent_runs.stream_run_events(run_id="x")
            ]
    assert isinstance(raised.value.__cause__, http.ConnectError)


@pytest.mark.parametrize(
    ("chunks", "content_type", "expected"),
    [
        ([b"\xff"], "text/event-stream", "ProtocolError"),
        (
            [b'data: {"type":"unknown"}\n\n'],
            "text/event-stream",
            "EventStreamParseError",
        ),
        ([COMPLETED], "text/html", "ProtocolError"),
    ],
    ids=["utf8", "schema", "media"],
)
async def test_backend_invalid_streams_close_the_response(
    http_backend, chunks, content_type, expected
):
    http, sdk = http_backend
    source = _chunks(http, chunks)
    error = await stream_failure(http_backend, source, content_type=content_type)
    assert isinstance(error, getattr(sdk, expected))
    assert source.closed


async def test_backend_undecodable_stream_is_a_protocol_error(http_backend):
    http, sdk = http_backend
    source = _chunks(http, [b"not gzip"])
    error = await stream_failure(http_backend, source, encoding="gzip")
    assert isinstance(error, sdk.ProtocolError)
    assert isinstance(error.__cause__, http.DecodingError)
    assert source.closed


@pytest.fixture(scope="module", params=["httpx", "httpx2"])
def backend_files(request):
    http = importlib.import_module(request.param)
    files = generate_python(build_ir(export_schema(app)), http_client=request.param)
    return http, files


@pytest.fixture
def http_backend(backend_files, tmp_path):
    http, files = backend_files
    with load_package(tmp_path / "sdk", files) as sdk:
        yield http, sdk


def _chunks(http, chunks, *, fail=False):
    class Stream(http.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            for chunk in chunks:
                yield chunk
            if fail:
                raise http.ReadError("disconnected")

        async def aclose(self):
            self.closed = True

    return Stream()
