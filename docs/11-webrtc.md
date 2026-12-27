# 11. WebRTC signaling

Canon carries [signaling](22-contracts.md#webrtc-messages). Media flows between peers.

```console
uv run --frozen uvicorn examples.webrtc.app:app
```

Select **Connect** in the [viewer](http://127.0.0.1:8000).

## Subscribe to a tracker

```python
from collections.abc import AsyncIterator

from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router
from fastapi_canon.integrations import Peer
from fastapi_canon.integrations.webrtc import Receive, Send


router = Router(namespace="trackers", prefix="/trackers")


@router.webrtc("/{tracker_id}", video=Send(), requires=can_view)
async def video(tracker_id: int, trackers: Inject[Trackers]) -> AsyncIterator[Peer]:
    async with trackers.subscribe(tracker_id) as peer:
        yield peer


feature = Feature(
    name="trackers",
    providers=[TrackerProvider],
    routers=[router],
)
app = Composition(features=[feature]).build(FastAPI())
```

- [Gates](15-authentication.md) run before ICE credentials are issued.
- Inject APP or SESSION services. Release the viewer in `finally` or `async with`.
- Gates, ICE issuance, peer setup and negotiation share `connection_timeout_seconds`
  (default 10). Disconnection starts a fresh recovery timeout.

## Watch from TypeScript

```ts
const api = createClient({ baseUrl: "https://api.example.com" });
// WebRTC-only SDKs also accept "wss://api.example.com".
const session = await api.trackers.video({ trackerId: 42 });
video.srcObject = session.stream;
stop.onclick = () => void session.close();
await session.waitForFirstFrame({ timeoutMs: 5000 });
const watch = new AbortController();
stopStats.onclick = () => watch.abort();
try {
  for await (const stats of session.watchVideo({
    intervalMs: 1000,
    stallTimeoutMs: 4000,
    signal: watch.signal,
  })) {
    console.log(stats.codec, stats.width, stats.height);
  }
} catch (error) {
  if (!watch.signal.aborted) throw error;
}
```

The viewer waits for both peers and the primary track. Options include `signal`,
`timeoutMs`, `onTrack` and `iceTransportPolicy: "relay"`. Await `session.closed` for the close code.

| Failure | Viewer result |
| --- | --- |
| Gate rejection or network loss during the handshake | `1006 signaling_failed` |
| Setup timeout after gates | `1013 connection_timeout`. The viewer allows one extra second for transport unless you set `timeoutMs`. |
| Declared failure after gates pass | `WebRtcError.code` and `.status` from the session's `errors` |
| No decoded frame progress within optional `stallTimeoutMs` | `TimeoutError` ends the watcher. The session stays open. |
| Normal close or shutdown | `watchVideo()` completes. Read `session.closed` for the reason. |
| Failure during playback | `session.closed` with `closeCode`, `reason` and any declared `status` |

Use `videoStats()` once or `watchVideo()` periodically (default 1000 ms).
Both report `framesDecoded`, `megabitsPerSecond`, `bufferMs`, `decodeMs`,
`relayed` and `roundTripMs`. Use `getStats()` for the full report.

## Send from TypeScript

| Server direction per kind | Browser |
| --- | --- |
| `Send()` | Receive |
| `Receive()` | Supply a live track in `localTracks` |
| `Duplex()` | Receive and optionally supply a local track |
| Omitted | Omit this kind |

```python
@router.webrtc(
    "/talk",
    audio=Receive(),
    video=Send(),
    offerer="browser",
    renegotiation=True,
)
async def talk(trackers: Inject[Trackers]) -> AsyncIterator[Peer]:
    async with trackers.intercom() as peer:
        yield peer
```

```ts
async function intercom(microphone: MediaStreamTrack, signal: AbortSignal) {
  await using session = await api.trackers.talk({
    localTracks: { audio: microphone },
    signal,
  });
  video.srcObject = session.stream;
  await session.closed;
}
```

`WebRtcSession` exposes `senders`. Incoming media adds the `ViewerSession` methods.
The caller owns local tracks and stops them.

## Negotiate again

Sessions accept one offer by default. Set `renegotiation=True` on each relay and
worker that supports repeated offers. With `offerer="browser"`, await each answer.

```ts
await using call = await api.trackers.talk({ localTracks: { audio: microphone } });
await call.renegotiate();
await call.renegotiate({ iceRestart: true, timeoutMs: 5000 });
```

With `offerer="peer"`, yield another `Offer` from `events()`. The browser answers
automatically. Restart ICE in the offering engine. Check media progress separately.

## Implement a peer

```python
class EnginePeer(Peer):
    async def events(self) -> AsyncIterator[PeerEvent]:
        yield Offer(sdp=await self.engine.create_offer())
        async for candidate in self.engine.candidates():
            yield IceCandidate(candidate=candidate, sdp_mline_index=0)
        yield IceComplete()
        await self.engine.connected()
        yield ConnectionState.CONNECTED
        async for state in self.engine.state_changes():
            yield state

    async def set_remote_description(self, description: Offer | Answer) -> None:
        await self.engine.apply(description.sdp)

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        await self.engine.add_candidate(candidate)
```

The peer offers by default. Set `offerer="browser"` for an answering backend.

End `events()` on release. Yield `ConnectionState.FAILED` on failure or raise a declared
error to send its code as the close reason.

## Configure ICE servers

```python
from fastapi_canon.integrations import IceServer, WebRTC


def ice_servers(user: Inject[User]) -> list[IceServer]:
    username, password = issue_turn_credentials(user)
    return [
        IceServer(urls="stun:turn.example.com:3478"),
        IceServer(
            urls=(
                "turn:turn.example.com:3478?transport=udp",
                "turn:turn.example.com:3478?transport=tcp",
                "turns:turn.example.com:443?transport=tcp",
            ),
            username=username,
            credential=password,
        ),
    ]


app = Composition(
    features=[feature],
    webrtc=WebRTC(ice_servers=ice_servers, connection_timeout_seconds=15),
).build(FastAPI())
```

Keep the TURN shared secret on the server. Use WSS in production.

## Relay and test from Python

Install `fastapi-canon` and `websockets>=15`. [Generate the client](06-codegen.md) from the worker app.

```toml
[codegen.targets.worker]
language = "python"
package = "worker_client"
client-name = "WorkerClient"
output = "clients"
transports = ["webrtc"]
```

```python
from worker_client import WorkerClient


@router.webrtc("/sessions/{session_id}/view", video=Send())
async def view(session_id: int, worker: Inject[WorkerClient]) -> AsyncIterator[Peer]:
    async with worker.trackers.video(
        tracker_id=session_id,
        open_timeout_seconds=2,
    ) as peer:
        yield peer
```

Match the upstream `offerer`, `audio` and `video`. Inspect `peer.close_code` and
`peer.close_reason` after a remote close.

| Python client | Behavior |
| --- | --- |
| `open_timeout_seconds` | Bounds credentials, connection and greeting. Defaults to the worker budget plus one second. |
| `ClientAuth` | Uses `transport="webrtc"`. Retries a denied 401 handshake once after renewal. |
| `ApiError` | Check `code` and `status` for opening failures. Catch declared errors with the operation's `Errors` tuple. |
| Context exit or `client.aclose()` | Closes signaling. The opening timer ends before the context body. |

```python
from fastapi_canon.integrations.webrtc import (
    Answer,
    Offer,
    SignalingPeer,
    signaling_peer,
)
from fastapi_canon.testing import InMemorySocketFactory


async def check_video() -> None:
    async with InMemorySocketFactory(app) as connect:
        socket = await connect("/trackers/42")
        peer: SignalingPeer = await signaling_peer(
            send=socket.send, receive=socket.recv
        )
        assert isinstance(await anext(peer.events()), Offer)
        await peer.set_remote_description(Answer(sdp="v=0"))
```

---

Previous: [10. Observability](10-observability.md) · [Docs](README.md) · Next: [12. MCP](12-mcp.md)
