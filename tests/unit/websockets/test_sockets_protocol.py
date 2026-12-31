import asyncio
import importlib
import socket as sockets
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import ModuleType

import pytest
import uvicorn

from tests.fixtures.socket_apps.socket_protocol.calculator import app

from .sdk import run_typescript_client

_RUNNER = """
import { createClient } from "@example/socket-protocol";
import { CalcError, CalcSession } from "@example/socket-protocol/bindings/calc";

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

async function main(baseUrl: string): Promise<void> {
  await using client = createClient({ baseUrl });
  const operations = await client.calculator.operations();
  assert(operations.join() === "add,multiply", `operations ${operations}`);

  await using calc = await client.calculator.session();
  assert(calc instanceof CalcSession, "the binding opens a CalcSession");
  const [sum, product] = await Promise.all([calc.add(2, 3), calc.multiply(4, 5)]);
  assert(sum === 5 && product === 20, `results ${sum} ${product}`);
  try {
    await calc.call("divide", 1, 0);
    throw new Error("divide should fail");
  } catch (error) {
    assert(error instanceof CalcError, `error ${String(error)}`);
  }
  console.log([sum, product].join(","));
}

void main("__BASE_URL__");
"""


@pytest.fixture
async def base_url() -> AsyncIterator[str]:
    ready = asyncio.Event()

    class Server(uvicorn.Server):
        async def startup(self, sockets: list[sockets.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            ready.set()

    with sockets.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = Server(uvicorn.Config(app, ws="websockets-sansio", log_level="error"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        await asyncio.wait_for(ready.wait(), 10)
        try:
            yield f"ws://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await serving


@pytest.fixture
def calc_client(socket_clients: Path) -> Iterator[ModuleType]:
    root = str(socket_clients / "socket_protocol" / "python")
    sys.path.insert(0, root)
    try:
        yield importlib.import_module("calc_client")
    finally:
        sys.path.remove(root)
        for name in [name for name in sys.modules if name.startswith("calc_client")]:
            del sys.modules[name]


async def test_the_python_binding_speaks_calc_over_a_real_socket(
    base_url: str, calc_client: ModuleType
) -> None:
    bound = importlib.import_module("calc_client.transport.websocket.bindings.calc")

    async with calc_client.CalculatorClient(base_url) as client:
        assert await client.calculator.operations() == ["add", "multiply"]
        async with client.calculator.session() as calc:
            assert isinstance(calc, bound.CalcSession)
            assert await asyncio.gather(calc.add(2, 3), calc.multiply(4, 5)) == [5, 20]
            with pytest.raises(bound.CalcError, match="divide"):
                await calc.call("divide", 1, 0)


async def test_the_typescript_binding_speaks_calc_over_a_real_socket(
    base_url: str, tmp_path: Path, socket_clients: Path
) -> None:
    result = await run_typescript_client(
        socket_clients / "socket_protocol",
        tmp_path,
        _RUNNER.replace("__BASE_URL__", base_url),
    )
    assert result == "5,20"
