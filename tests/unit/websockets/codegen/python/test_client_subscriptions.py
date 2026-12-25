import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal, get_args, get_type_hints

import pytest
from fastapi_canon import Error, Router
from fastapi_canon.websockets.codegen import PythonClientOptions
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.testing import InMemorySocketFactory
from pydantic import Field

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websocket_runtime import write_python_runtime
from tests.fixtures.websockets import CamelModel, app_for
from tests.unit.websockets.codegen.helpers import imported_package


class SessionParams(CamelModel):
    session_id: str


class SessionEvent(CamelModel):
    value: str


class FailureDetails(CamelModel):
    resource_id: int


class SessionMissing(Exception):
    def __init__(self, resource_id: int) -> None:
        self.resource_id = resource_id


def _failure(error: SessionMissing) -> FailureDetails:
    return FailureDetails(resource_id=error.resource_id)


SESSION_MISSING = Error(
    error=SessionMissing, status=404, code="session_missing", extensions=_failure
)


@pytest.mark.parametrize(
    ("raises", "error_name", "code", "resource_id"),
    [
        ([SESSION_MISSING], "SessionMissingError", "session_missing", 42),
        ([], "WebSocketRemoteError", "internal_error", None),
    ],
    ids=["declared", "undeclared"],
)
async def test_generated_python_subscription_errors_are_typed(
    tmp_path: Path,
    raises: list[Error],
    error_name: str,
    code: str,
    resource_id: int | None,
) -> None:
    async with asyncio.timeout(10):
        router = Router(namespace="session")

        @router.ws.stream(raises=raises)
        async def events() -> AsyncIterator[SessionEvent]:
            yield SessionEvent(value="first")
            raise SessionMissing(42)

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])
        package = f"failure_subscription_client_{code}"
        write_python_runtime(
            contract_of(
                service, title="Session", base_url="ws://localhost"
            ).to_openrpc(),
            tmp_path / package,
            PythonClientOptions(package=package, client_name="SessionClient"),
        )
        with imported_package(tmp_path, package) as module:
            async with (
                InMemorySocketFactory(app_for(service)) as socket_factory,
                module.SessionClient.connect(socket_factory=socket_factory) as client,
            ):
                reopened = asyncio.Event()

                async def on_reopen() -> None:
                    reopened.set()

                stream = client.session.events(on_reopen=on_reopen)
                async with aclosing(stream):
                    assert (await asyncio.wait_for(anext(stream), 1)).value == "first"
                    with pytest.raises(getattr(module, error_name)) as caught:
                        await asyncio.wait_for(anext(stream), 1)
                    assert caught.value.code == code
                    assert not reopened.is_set()
                    problem = getattr(caught.value, "problem", None)
                    assert getattr(problem, "resource_id", None) == resource_id


class Snapshot(CamelModel):
    type: Literal["snapshot"] = "snapshot"


class LampChanged(CamelModel):
    type: Literal["lamp.changed"] = "lamp.changed"
    lamp_id: str


type HomeEvent = Annotated[Snapshot | LampChanged, Field(discriminator="type")]


async def test_generated_python_streams_keep_the_name_of_a_union(
    tmp_path: Path,
) -> None:
    async with asyncio.timeout(10):
        router = Router(namespace="home")

        @router.ws.stream()
        async def watch() -> AsyncIterator[HomeEvent]:
            yield Snapshot()
            yield LampChanged(lamp_id="desk")

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])
        package = "named_union_client"
        write_python_runtime(
            contract_of(service, title="Home", base_url="ws://localhost").to_openrpc(),
            tmp_path / package,
            PythonClientOptions(package=package, client_name="HomeClient"),
        )
        with imported_package(tmp_path, package) as module:
            async with (
                InMemorySocketFactory(app_for(service)) as socket_factory,
                module.HomeClient.connect(socket_factory=socket_factory) as client,
            ):
                declared = get_type_hints(type(client.home).watch)["return"]
                assert get_args(declared) == (module.HomeEvent,)
                stream = client.home.watch()
                async with aclosing(stream):
                    first = await asyncio.wait_for(anext(stream), 1)
                    second = await asyncio.wait_for(anext(stream), 1)
                assert isinstance(first, module.Snapshot)
                assert isinstance(second, module.LampChanged)
                assert second.type is module.HomeEventType.LAMP_CHANGED


async def test_generated_python_subscription_roundtrip(tmp_path: Path) -> None:
    async with asyncio.timeout(10):
        router = Router(namespace="session")
        stopped = asyncio.Event()

        @router.ws.stream()
        async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
            try:
                yield SessionEvent(value=params.session_id)
                await asyncio.Future()
            finally:
                stopped.set()

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])
        package = "subscription_client"
        write_python_runtime(
            contract_of(
                service, title="Session", base_url="ws://localhost"
            ).to_openrpc(),
            tmp_path / package,
            PythonClientOptions(
                package=package,
                client_name="SessionClient",
            ),
        )
        with imported_package(tmp_path, package) as module:
            async with (
                InMemorySocketFactory(app_for(service)) as socket_factory,
                module.SessionClient.connect(socket_factory=socket_factory) as client,
            ):
                stream = client.session.events(session_id="abc")
                async with aclosing(stream):
                    result = await asyncio.wait_for(anext(stream), 1)
                    assert result.value == "abc"
                await asyncio.wait_for(stopped.wait(), 1)


class ReconnectingSocket:
    def __init__(self, generation: int) -> None:
        self.generation = generation
        self.frames: asyncio.Queue[str | BaseException] = asyncio.Queue()
        self.methods: list[str] = []

    async def send(self, raw: str) -> None:
        request = json.loads(raw)
        method = request["method"]
        self.methods.append(method)
        opening = method.endswith(".open")
        result = {"streamId": "1"} if opening else None
        self.frames.put_nowait(
            json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
        )
        if opening:
            self.notify(payload={"value": str(self.generation)})

    def notify(self, **values: object) -> None:
        params = {"streamId": "1", **values}
        self.frames.put_nowait(
            json.dumps({"jsonrpc": "2.0", "method": "session.events", "params": params})
        )

    async def recv(self) -> str:
        frame = await self.frames.get()
        if isinstance(frame, BaseException):
            raise frame
        return frame

    async def close(self) -> None: ...


@asynccontextmanager
async def _reconnecting_client(
    tmp_path: Path,
) -> AsyncIterator[tuple[Any, list[ReconnectingSocket]]]:
    router = Router(namespace="session")

    @router.ws.stream()
    async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
        yield SessionEvent(value=params.session_id)

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    package = "reconnect_subscription_client"
    write_python_runtime(
        contract_of(service, title="Session", base_url="ws://localhost").to_openrpc(),
        tmp_path / package,
        PythonClientOptions(package=package, client_name="SessionClient"),
    )
    sockets: list[ReconnectingSocket] = []

    async def socket_factory(*_: object, **__: object) -> ReconnectingSocket:
        sockets.append(ReconnectingSocket(len(sockets) + 1))
        return sockets[-1]

    with imported_package(tmp_path, package) as module:
        async with (
            asyncio.timeout(10),
            module.SessionClient.connect(
                socket_factory=socket_factory,
                reconnect=True,
                reconnect_initial_delay_seconds=0.001,
            ) as client,
        ):
            yield client, sockets


@pytest.mark.parametrize("asynchronous", [True, False], ids=["async", "sync"])
async def test_subscription_reports_a_reopen_before_its_next_message(
    tmp_path: Path, asynchronous: bool
) -> None:
    async with _reconnecting_client(tmp_path) as (client, sockets):
        reopened: list[int] = []

        def refresh() -> None:
            reopened.append(len(sockets))

        async def refresh_later() -> None:
            await asyncio.sleep(0)
            refresh()

        stream = client.session.events(
            session_id="abc", on_reopen=refresh_later if asynchronous else refresh
        )
        async with aclosing(stream):
            assert (await anext(stream)).value == "1"
            assert reopened == []
            sockets[0].frames.put_nowait(ConnectionResetError("dropped"))
            assert (await anext(stream)).value == "2"
            assert reopened == [2]
        assert reopened == [2]
        assert sockets[1].methods == ["session.events.open", "session.events.cancel"]


async def test_subscription_surfaces_a_failing_reopen_callback(tmp_path: Path) -> None:
    async def fail() -> None:
        raise LookupError("snapshot failed")

    async with _reconnecting_client(tmp_path) as (client, sockets):
        stream = client.session.events(session_id="abc", on_reopen=fail)
        async with aclosing(stream):
            assert (await anext(stream)).value == "1"
            sockets[0].frames.put_nowait(ConnectionResetError("dropped"))
            with pytest.raises(LookupError, match="snapshot failed"):
                await anext(stream)


async def test_completed_subscription_does_not_report_a_reopen(tmp_path: Path) -> None:
    reopened = asyncio.Event()

    async with _reconnecting_client(tmp_path) as (client, sockets):
        stream = client.session.events(session_id="abc", on_reopen=reopened.set)
        async with aclosing(stream):
            assert (await anext(stream)).value == "1"
            sockets[0].notify(complete=True)
            assert [event async for event in stream] == []
    assert not reopened.is_set()
