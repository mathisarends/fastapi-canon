import importlib
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate

type Call = Callable[[ModuleType, Any], Awaitable[object]]


@pytest.fixture(scope="module", params=["httpx", "httpx2"])
def backend(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[ModuleType, ModuleType]:
    root = tmp_path_factory.mktemp(request.param)
    package = f"errors_{request.param}"
    generate(load_config(_config(root, package, request.param)))
    sys.path.insert(0, str(root / "clients"))
    try:
        return importlib.import_module(request.param), importlib.import_module(package)
    finally:
        sys.path.pop(0)


async def _request(sdk: ModuleType, api: Any) -> object:
    return await api.settings.save(body=sdk.settings.Settings(title="a"))


async def _stream(_: ModuleType, api: Any) -> object:
    return [event async for event in api.settings.events()]


async def _download(_: ModuleType, api: Any) -> object:
    async with api.settings.export() as response:
        return await response.aread()


async def _socket(sdk: ModuleType, api: Any) -> object:
    return await api.settings.notify(message=sdk.settings.SocketPing())


@pytest.mark.parametrize("url", ["http://worker:abc", "http://\x00"])
@pytest.mark.parametrize("call", [_request, _stream, _download, _socket])
async def test_a_malformed_base_url_is_a_transport_error(
    backend: tuple[ModuleType, ModuleType], call: Call, url: str
) -> None:
    _, sdk = backend
    async with sdk.Service(url) as api:
        with pytest.raises(sdk.TransportError):
            await call(sdk, api)


@pytest.mark.parametrize("call", [_request, _stream, _download])
async def test_an_error_from_a_response_hook_is_a_transport_error(
    backend: tuple[ModuleType, ModuleType], call: Call
) -> None:
    http, sdk = backend

    async def reject(response: Any) -> None:
        response.raise_for_status()

    async with (
        http.AsyncClient(
            transport=http.MockTransport(lambda _: http.Response(503)),
            event_hooks={"response": [reject]},
        ) as native,
        sdk.Service("http://test", http_client=native) as api,
    ):
        with pytest.raises(sdk.TransportError) as raised:
            await call(sdk, api)
    assert isinstance(raised.value.__cause__, http.HTTPStatusError)


async def test_a_download_block_keeps_the_errors_the_caller_raises(
    backend: tuple[ModuleType, ModuleType],
) -> None:
    http, sdk = backend
    headers = {"Content-Type": "application/octet-stream"}
    answer = http.MockTransport(lambda _: http.Response(200, headers=headers))
    async with (
        http.AsyncClient(transport=answer) as native,
        sdk.Service("http://test", http_client=native) as api,
    ):
        with pytest.raises(http.InvalidURL):
            async with api.settings.export():
                http.URL("http://worker:abc")


def _config(root: Path, package: str, http_client: str) -> Path:
    config = root / "fastapi-canon.toml"
    config.write_text(
        f'''[codegen]
version = 2
app = "tests.fixtures.app_sdk_defaults:app"

[codegen.targets.sdk]
language = "python"
output = "clients"
package = "{package}"
client-name = "Service"
python-http-client = "{http_client}"
''',
        encoding="utf-8",
    )
    return config
