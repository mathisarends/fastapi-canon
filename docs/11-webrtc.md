# 11. WebRTC signaling

Connect a browser to a WebRTC peer that your application owns.
Canon carries signaling over one WebSocket per viewer. Media travels between
the peers, directly or through TURN.

Try the [local example](../examples/webrtc/app.py) with two browser peers.
Run `uv run --frozen uvicorn examples.webrtc.app:app`, open
[the viewer](http://127.0.0.1:8000) and select **Connect**. The sender
streams a canvas clock without camera access.

## Subscribe to a tracker

Yield one [peer](#implement-a-peer) per viewer from an async generator.
Here `trackers` owns the subscription and `can_view` checks access to the tracker.

```python
from collections.abc import AsyncIterator

from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject
from fastapi_canon.integrations.webrtc import Peer, webrtc


@webrtc("/trackers/{tracker_id}", video="sendonly", requires=can_view)
async def video(tracker_id: int, trackers: Inject[Trackers]) -> AsyncIterator[Peer]:
    async with trackers.subscribe(tracker_id) as peer:
        yield peer


feature = Feature(
    name="trackers",
    providers=[TrackerProvider],
    webrtc=[video],
)
app = Composition(features=[feature]).build(FastAPI())
```

Register the decorated function in `Feature(webrtc=[...])` to enable
signaling. All endpoints share one default configuration with no ICE servers
and a 10-second connection timeout.

Declare [gates](05-composition.md#access-gates) on `@webrtc`. Endpoints also
inherit the composition's [shared prefix and root gates](05-composition.md#a-shared-prefix).
They run before ICE credentials are issued or the subscription opens.

Check the browser Origin [in a gate](05-composition.md#trusted-origins) when
using cookies. Declare application errors with `raises=`
to reject the handshake with their HTTP status where the ASGI server supports it.

After the gates pass, one timeout covers issuing ICE credentials, opening
the peer and connecting it. Expiry rejects the handshake with HTTP 503 or
closes an accepted socket with 1013. Each disconnect after connecting gets a
fresh recovery timeout.

Use APP or SESSION services in the generator. Gates and ICE providers can
use a short REQUEST scope. The build fails if one of them needs a missing service.

Make peer calls cancellable. When the viewer leaves, Canon cancels pending
work. Release this viewer in `finally` or `async with` and give remote leases
an expiry.

## Watch from TypeScript

[Generate the TypeScript app SDK](06-codegen.md#one-typescript-package).
For the tracker above, give an autoplaying video element the session stream.

```ts
const session = await api.trackers.video({ tracker_id: 42 });
video.srcObject = session.stream;
stop.onclick = () => void session.close();
await session.waitForFirstFrame({ timeoutMs: 5000 });
const stats = await session.videoStats();
console.log(stats?.codec, stats?.width, stats?.height);
```

The browser only receives media, including when the peer declares `sendrecv`.
Pass path and query arguments together using their wire names. Pass `signal`,
`timeoutMs`, `iceTransportPolicy: "relay"` or `onTrack` as a second argument.
For routes without inputs, pass only the options. Setup includes authentication
and defaults to the exported server timeout.

Use cookies or a query ticket for `webrtc`. Keep its name distinct from query
inputs. On `credentials_expired`, the SDK requests a credential refresh for
the next call. Open a new viewer to resume.

The call resolves when both peers connect and the primary track arrives
(video when declared, otherwise audio). Use `session.tracks` and
`session.receivers` for all tracks or `onTrack` for early receiver settings.

Use `waitForFirstFrame()` to wait for decoding on the primary video track.
Its timer defaults to the setup duration. A timeout or abort via its own
`signal` ends only the wait. Audio-only sessions reject with `NotSupportedError`.
Use the video element's `requestVideoFrameCallback()` to check presentation.

Call `videoStats()` for a snapshot. It returns `undefined` until video stats
exist. Compare `framesDecoded` to detect stalls. Read `megabitsPerSecond`,
`bufferMs` and `decodeMs` from consecutive samples. Use `relayed` and
`roundTripMs` to inspect the path. Unavailable fields are `undefined`.

Use `getStats()` for the full report. Await `session.closed` for the close
code and reason. Aborting the viewer signal or closing the client also closes
the viewer.

## Implement a peer

Implement `Peer` structurally on your adapter. The peer owns its WebRTC engine,
its tracks and any SDP restrictions.

| Method | Contract |
| --- | --- |
| `events()` | Yield local `Offer`, `Answer`, `IceCandidate`, `IceComplete` and `ConnectionState` events in order. Finish the iterator to close signaling. |
| `await set_remote_description(description)` | Apply the browser's description. For an incoming offer, produce an answer through `events()`. |
| `await add_ice_candidate(candidate)` | Apply the browser's candidate. `None` ends remote gathering. |

The peer offers by default. Set `offerer="browser"` for an answering backend.
`audio` and `video` describe the intended directions: `sendonly`, `recvonly`,
`sendrecv` or the default `inactive`. The peer must enforce them.

Report `ConnectionState.CONNECTED` from the engine once connected. Open a new
session after a failure. Each connection supports one offer/answer exchange.

Give engine calls a shorter timeout than the connection. Errors they raise,
including `TimeoutError`, close signaling with 1011 and reach the server log.

## Relay and test from Python

`signaling_peer` speaks this signaling as a `Peer` over any pair of send and
receive functions. Yield it to relay the session of another Canon endpoint:

```python
from websockets.asyncio.client import connect

from fastapi_canon.integrations.webrtc import signaling_peer


@webrtc("/sessions/{session_id}/view", video="sendonly")
async def view(session_id: int, workers: Inject[Workers]) -> AsyncIterator[Peer]:
    async with connect(workers.signaling_url(session_id)) as worker:
        yield await signaling_peer(send=worker.send, receive=worker.recv)
```

Match the upstream `offerer`, `audio` and `video` on your relay. A mismatch
rejects the handshake with HTTP 502. Configure the viewer's ICE servers
separately. `peer.ice_servers` holds the upstream servers.

`events()` ends after
`closed`, `failed` or a normal close. Any other close raises `WebSocketException`
with the upstream `code` and `reason`, which a relay passes on to its viewer.
A lost connection raises the transport's own error.

Test a route in process with the same peer and
[`InMemorySocketFactory`](integrations/websockets/13-deployment-and-testing.md#simulate-failures):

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

## Connect a browser

Add `WebRTC` to the composition to configure ICE servers or change
`connection_timeout_seconds`. Pass a sequence of `IceServer` values or a sync
or async provider. The provider can use path variables and `Inject` to issue
short-lived credentials. Keep the TURN shared secret on the server.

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

Configure the external peer separately. ICE selects the path. TURN over TLS
on port 443 can still be blocked by HTTPS-only proxies. There is no media
fallback through Canon.

Use WSS in production. The [browser example](../examples/webrtc/index.html)
implements these JSON text messages:

| Message | Sender | Content |
| --- | --- | --- |
| `session` | Server, first | `iceServers` for `RTCPeerConnection`, `offerer`, `audio`, `video` |
| `offer`, `answer` | Both | `sdp` |
| `candidate` | Both | The fields of `RTCIceCandidate.toJSON()` |
| `ice_complete` | Both | Sent when gathering finishes |
| `state` | Server | The peer's connection state |

Keep signaling open for as long as you watch. It closes with these codes:

| Code | Reason |
| --- | --- |
| 1002 | Malformed or out-of-order message |
| 1003 | Binary frame |
| 1008 | Expired credentials, or more than 256 ICE messages |
| 1009 | Browser frame over 128 KiB |
| 1011 | Peer failure |
| 1013 | Connection timeout |

---

Previous: [10. Observability](10-observability.md) · [Learning path](README.md) · Next: [12. MCP](12-mcp.md)
