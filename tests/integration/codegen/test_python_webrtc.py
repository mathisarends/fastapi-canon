import asyncio
import importlib
import sys
from collections.abc import AsyncIterator
from types import ModuleType
from typing import Any

import pytest
from fastapi import FastAPI, WebSocket
from starlette.responses import Response

from fastapi_canon import Composition, Feature, Router, public
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.integrations import Peer
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    Offer,
    Send,
    SignalingPeer,
    signaling_peer,
)
from fastapi_canon.testing import InMemorySocketFactory
from tests.fixtures.app_sdk_webrtc import app as video
from tests.fixtures.server import serve


@pytest.fixture(scope="module")
def video_sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    root = tmp_path_factory.mktemp("video")
    config = root / "fastapi-canon.toml"
    config.write_text(
        """[codegen]
version = 2
app = "tests.fixtures.app_sdk_webrtc:app"

[codegen.targets.sdk]
language = "python"
output = "clients"
package = "video_client"
client-name = "Service"
transports = ["webrtc"]
""",
        encoding="utf-8",
    )
    generate(load_config(config))
    sys.path.insert(0, str(root / "clients"))
    try:
        return importlib.import_module("video_client")
    finally:
        sys.path.pop(0)


async def test_python_webrtc_opens_a_typed_peer_and_releases_it(
    video_sdk: ModuleType,
) -> None:
    async with (
        asyncio.timeout(10),
        serve(video) as base,
        video_sdk.Service(base.replace("ws://", "http://") + "/") as api,
    ):
        async with api.sessions.video(session_id="test ?#") as peer:
            assert isinstance(peer, SignalingPeer)
            await peer.set_remote_description(Offer(sdp="camera"))
            events = peer.events()
            assert await anext(events) == Answer(sdp="camera")
            assert await anext(events) == ConnectionState.CONNECTED
        assert await anext(events, None) is None
        assert peer.close_code == 1000
        async with api.cameras.watch(
            camera_id=77, quality="hd", tag=["a b", "a&b"]
        ) as camera:
            assert await anext(camera.events()) == Offer(sdp="77 hd ['a b', 'a&b']")
        with pytest.raises(video_sdk.sessions.VideoErrors) as denied:
            async with api.sessions.video(session_id="busy"):
                pytest.fail("admission should have failed")
        assert isinstance(denied.value, video_sdk.WebRTCVideoUnavailableError)
        assert (denied.value.code, denied.value.status) == ("video_unavailable", 503)


async def test_python_webrtc_bounds_the_greeting_and_closes_the_socket(
    video_sdk: ModuleType,
) -> None:
    worker = FastAPI()
    closed = asyncio.Event()

    @worker.websocket("/api/v1/radio")
    async def hold(socket: WebSocket) -> None:
        await socket.accept()
        if (await socket.receive())["type"] == "websocket.disconnect":
            closed.set()

    async with (
        asyncio.timeout(10),
        serve(worker) as base,
        video_sdk.Service(base) as api,
    ):
        with pytest.raises(video_sdk.TransportError) as timeout:
            async with api.cameras.listen(open_timeout_seconds=0.3):
                pytest.fail("the worker never sent a greeting")
        assert timeout.value.code == "connection_timeout"
        await closed.wait()


async def test_python_webrtc_client_shutdown_interrupts_open_and_active_peers(
    video_sdk: ModuleType,
) -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def headers(context: Any) -> dict[str, str]:
        if context.url.endswith("/radio"):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        return {}

    auth = video_sdk.ClientAuth(get_credentials=headers)
    async with (
        asyncio.timeout(10),
        serve(video) as base,
        video_sdk.Service(base, auth=auth) as api,
        api.sessions.video(session_id="test") as active,
    ):
        pending = asyncio.create_task(api.cameras.listen().__aenter__())
        await started.wait()
        await api.aclose()
        with pytest.raises(RuntimeError, match="closed"):
            await pending
        assert stopped.is_set()
        assert await anext(active.events(), None) is None
        assert active.close_code == 1000
        with pytest.raises(RuntimeError, match="closed"):
            async with api.cameras.listen():
                pytest.fail("the client is closed")


async def test_python_webrtc_renews_a_denied_handshake_before_reading_the_greeting(
    video_sdk: ModuleType,
) -> None:
    worker = FastAPI()
    tokens: list[str] = []
    credential = "old"

    @worker.websocket("/prefix/api/v1/radio")
    async def listen(socket: WebSocket) -> None:
        tokens.append(socket.headers["authorization"])
        if tokens[-1] == "old":
            await socket.send_denial_response(Response(status_code=401))
            return
        await socket.accept()
        await socket.send_json(
            {
                "type": "session",
                "offerer": "peer",
                "video": "inactive",
                "audio": "sendonly",
                "iceServers": [],
            }
        )
        await socket.close(1001, "worker_shutdown")

    async def headers(context: Any) -> dict[str, str]:
        assert context.transport == "webrtc"
        return {"Authorization": credential}

    async def renew(context: Any) -> bool:
        nonlocal credential
        assert context.url.endswith("/prefix/api/v1/radio")
        credential = "new"
        return True

    auth = video_sdk.ClientAuth(get_credentials=headers, on_credentials_expired=renew)
    async with (
        asyncio.timeout(10),
        serve(worker) as base,
        video_sdk.Service(base + "/prefix", auth=auth) as api,
        api.cameras.listen() as peer,
    ):
        assert await anext(peer.events(), None) is None
        assert (peer.close_code, peer.close_reason) == (1001, "worker_shutdown")
        assert tokens == ["old", "new"]


@pytest.mark.parametrize(
    "greeting",
    [
        "invalid",
        '{"type":"session","audio":"inactive","video":"sendonly","offerer":"peer","iceServers":[]}',
        pytest.param(
            '{"type":"session","audio":"inactive","video":"sendonly","offerer":"browser","iceServers":[]}',
            id="worker-without-renegotiation",
        ),
    ],
)
async def test_python_webrtc_rejects_bad_greetings_and_releases_the_connection(
    video_sdk: ModuleType,
    greeting: str,
) -> None:
    worker = FastAPI()
    closed = asyncio.Event()

    @worker.websocket("/api/v1/sessions/test/video")
    async def stream(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text(greeting)
        if (await socket.receive())["type"] == "websocket.disconnect":
            closed.set()

    async with (
        asyncio.timeout(10),
        serve(worker) as base,
        video_sdk.Service(base) as api,
    ):
        with pytest.raises(video_sdk.ProtocolError):
            async with api.sessions.video(session_id="test"):
                pytest.fail("invalid worker greeting")
        await closed.wait()


async def test_python_webrtc_worker_can_be_yielded_directly_as_a_canon_peer(
    video_sdk: ModuleType,
) -> None:
    async with (
        asyncio.timeout(10),
        serve(video) as base,
        video_sdk.Service(base) as worker,
    ):
        router = Router(requires=public)
        released = asyncio.Event()

        @router.webrtc("/watch", offerer="browser", video=Send())
        async def watch() -> AsyncIterator[Peer]:
            async with worker.sessions.video(
                session_id="test", open_timeout_seconds=2
            ) as peer:
                yield peer
            released.set()

        gateway = Composition(
            features=[Feature(name="gateway", routers=[router])],
        ).build(FastAPI())
        async with InMemorySocketFactory(gateway) as connect:
            socket = await connect("/watch")
            remote = await signaling_peer(send=socket.send, receive=socket.recv)
            await remote.set_remote_description(Offer(sdp="browser"))
            events = remote.events()
            assert await anext(events) == Answer(sdp="browser")
            assert await anext(events) == ConnectionState.CONNECTED
            await socket.close()
            await released.wait()


async def test_python_webrtc_opening_does_not_wrap_the_callers_exceptions(
    video_sdk: ModuleType,
) -> None:
    async with (
        asyncio.timeout(10),
        serve(video) as base,
        video_sdk.Service(base) as client,
    ):
        with pytest.raises(TimeoutError, match="user code"):
            async with client.cameras.listen() as peer:
                raise TimeoutError("user code")
        assert await anext(peer.events(), None) is None
        with pytest.raises(ValueError, match="path parameter"):
            async with client.sessions.video(session_id=".."):
                pytest.fail("dot segments must not escape the contracted path")
