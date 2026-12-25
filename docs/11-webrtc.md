# 11. WebRTC signaling

Connect a browser to a WebRTC peer that your application owns. Canon carries the signaling.
Media flows directly between the peers.

```console
uv run --frozen uvicorn examples.webrtc.app:app
```

Open [the local viewer](http://127.0.0.1:8000) and select **Connect**.

## Subscribe to a tracker

Yield one peer per viewer:

```python
from collections.abc import AsyncIterator

from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router
from fastapi_canon.integrations.webrtc import Peer


router = Router(namespace="trackers", prefix="/trackers")


@router.webrtc("/{tracker_id}", video="sendonly", requires=can_view)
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
- Setup must finish within 10 seconds, or the viewer gets a 503 or close code 1013.

## Watch from TypeScript

```ts
const session = await api.trackers.video({ trackerId: 42 });
video.srcObject = session.stream;
stop.onclick = () => void session.close();
await session.waitForFirstFrame({ timeoutMs: 5000 });
const stats = await session.videoStats();
console.log(stats?.codec, stats?.width, stats?.height);
```

The call resolves when the first track arrives. Pass `signal`, `timeoutMs`, `onTrack` or
`iceTransportPolicy: "relay"` as the second argument. Await `session.closed` for the close code.

`videoStats()` also returns `framesDecoded`, `megabitsPerSecond`, `bufferMs`, `decodeMs`,
`relayed` and `roundTripMs`. Use `getStats()` for the full report.

## Implement a peer

```python
class EnginePeer(Peer):
    async def events(self) -> AsyncIterator[PeerEvent]:
        yield Offer(sdp=await self.engine.create_offer())
        async for candidate in self.engine.candidates():
            yield IceCandidate(candidate=candidate)
        yield IceComplete()
        await self.engine.connected()
        yield ConnectionState.CONNECTED

    async def set_remote_description(self, description: Offer | Answer) -> None:
        await self.engine.apply(description.sdp)

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        await self.engine.add_candidate(candidate)
```

The peer offers by default. Set `offerer="browser"` for an answering backend. Declare `audio`
and `video` as `sendonly`, `recvonly`, `sendrecv` or `inactive`.

## Configure ICE servers

```python
from fastapi_canon.integrations.webrtc import IceServer, WebRTC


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

`signaling_peer` returns a `SignalingPeer` that relays another Canon session:

```python
from websockets.asyncio.client import connect

from fastapi_canon.integrations.webrtc import signaling_peer


@router.webrtc("/sessions/{session_id}/view", video="sendonly")
async def view(session_id: int, workers: Inject[Workers]) -> AsyncIterator[Peer]:
    async with connect(workers.signaling_url(session_id)) as worker:
        yield await signaling_peer(send=worker.send, receive=worker.recv)
```

Match the upstream `offerer`, `audio` and `video`. Test a route in process the same way:

```python
from fastapi_canon.integrations.webrtc import Answer, Offer, signaling_peer
from fastapi_canon.websockets.testing import InMemorySocketFactory


async def check_video() -> None:
    async with InMemorySocketFactory(app) as connect:
        socket = await connect("/trackers/42")
        peer = await signaling_peer(send=socket.send, receive=socket.recv)
        assert isinstance(await anext(peer.events()), Offer)
        await peer.set_remote_description(Answer(sdp="v=0"))
```

## Wire messages

| Message | Sender | Content |
| --- | --- | --- |
| `session` | Server, first | `iceServers` for `RTCPeerConnection`, `offerer`, `audio`, `video` |
| `offer`, `answer` | Both | `sdp` |
| `candidate` | Both | The fields of `RTCIceCandidate.toJSON()` |
| `ice_complete` | Both | Sent when gathering finishes |
| `state` | Server | The peer's connection state |

| Code | Reason |
| --- | --- |
| 1002 | Malformed or out-of-order message |
| 1003 | Binary frame |
| 1008 | Expired credentials, or more than 256 ICE messages |
| 1009 | Browser frame over 128 KiB |
| 1011 | Peer failure |
| 1013 | Connection timeout |

---

Previous: [10. Observability](10-observability.md) · [Docs](README.md) · Next: [12. MCP](12-mcp.md)
