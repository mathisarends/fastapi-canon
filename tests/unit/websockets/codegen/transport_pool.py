import asyncio
import importlib
from types import SimpleNamespace


class Transport:
    def __init__(self):
        self.closed = asyncio.get_running_loop().create_future()

    async def request(self, method, params=None, *, metadata=None):
        return "ok"

    async def stream_messages(self):
        if False:
            yield {}

    async def aclose(self):
        if not self.closed.done():
            self.closed.set_result(None)


class Clock:
    def __init__(self, monkeypatch, runtime):
        self.sleeps = asyncio.Queue()
        self.timers = asyncio.Queue()
        proxy = SimpleNamespace(**vars(asyncio))
        proxy.sleep = self.sleep
        proxy.timeout = self.timeout
        for suffix in ("connection", "core"):
            module = importlib.import_module(f"{runtime.__name__}.{suffix}")
            monkeypatch.setattr(module, "asyncio", proxy)

    async def sleep(self, delay):
        release = asyncio.Event()
        self.sleeps.put_nowait((delay, release))
        await release.wait()

    def timeout(self, delay):
        waiting = asyncio.timeout(None)
        if delay is not None:
            self.timers.put_nowait((delay, waiting))
        return waiting


def pool(runtime, factory, **options):
    async def open_transport(*args, **kwargs):
        return await factory(*args, **kwargs), 0

    return runtime.WebSocketTransportPool(
        endpoints=[SimpleNamespace(connection="a", url="ws://test", subprotocols=())],
        transport_factory=open_transport,
        request_timeout_seconds=None,
        **options,
    )
