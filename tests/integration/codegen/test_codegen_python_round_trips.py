import importlib
import json
import sys
from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import ModuleType
from typing import Any

import pytest

from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from tests.fixtures.app_sdk_round_trips import app
from tests.fixtures.server import serve


@pytest.fixture(scope="module")
def sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    root = tmp_path_factory.mktemp("animals")
    config = root / "fastapi-canon.toml"
    config.write_text(
        """[codegen]
version = 2
app = "tests.fixtures.app_sdk_round_trips:app"

[codegen.targets.sdk]
language = "python"
output = "clients"
package = "animals_client"
client-name = "Service"
""",
        encoding="utf-8",
    )
    generate(load_config(config))
    sys.path.insert(0, str(root / "clients"))
    try:
        return importlib.import_module("animals_client")
    finally:
        sys.path.pop(0)


async def test_a_plain_union_keeps_its_variant_over_http_and_sse(
    sdk: ModuleType,
) -> None:
    dog = sdk.animals.Dog(value=1)
    envelope = sdk.animals.Envelope(animal=dog, pack=[dog])
    async with _service(sdk) as api:
        assert await api.animals.adopt(body=envelope) == ["Dog", "Dog"]
        events = [names async for names in api.animals.adopted(body=envelope)]
        assert events == [["Dog", "Dog"]]


async def test_a_plain_union_keeps_its_variant_over_websocket(sdk: ModuleType) -> None:
    dog = sdk.animals.SocketDog(value=1)
    envelope = sdk.animals.SocketEnvelope(animal=dog, pack=[dog])
    async with _service(sdk) as api:
        names = await api.animals.register(envelope=envelope)
        assert names == ["SocketDog", "SocketDog"]
        async with api.animals.shelter() as socket:
            await socket.send(envelope)
            assert await socket.receive() == ["SocketDog", "SocketDog"]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="omitted"),
        pytest.param({"data": None}, id="explicit-null"),
        pytest.param({"retries": 3}, id="explicit-default"),
    ],
)
async def test_typed_sockets_send_only_set_fields_and_constants(
    sdk: ModuleType, fields: dict[str, Any]
) -> None:
    async with _service(sdk) as api, api.animals.inspect() as socket:
        await socket.send(sdk.animals.Payload(**fields))
        (received,) = await socket.receive()
    assert json.loads(received) == {"type": "payload", **fields}


@asynccontextmanager
async def _service(sdk: ModuleType) -> AsyncIterator[Any]:
    async with (
        timeout(15),
        serve(app) as base,
        sdk.Service(base.replace("ws://", "http://")) as api,
    ):
        yield api
