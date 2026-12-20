# 11. WebRTC signaling

Unreleased. Connect a browser to a WebRTC peer that your application owns.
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


feature = Feature(name="trackers", providers=[TrackerProvider], integrations=[video])
app = Composition(features=[feature]).build(FastAPI())
```

Register the decorated function in `Feature(integrations=[...])` to enable
signaling. All endpoints share one default configuration with no ICE servers
and a 10-second connection timeout.

Declare [gates](05-composition.md#access-gates) on `@webrtc`. Endpoints also
inherit the composition's [shared prefix and root gates](05-composition.md#a-shared-prefix).
Check the browser Origin when using cookies. Gates run before ICE credentials
are issued or the subscription opens. Declare application errors with `raises=`
to reject the handshake with their HTTP status where the ASGI server supports it.

Use APP or SESSION services in the generator. Gates and ICE providers can
use a short REQUEST scope. The build fails if one of them needs a missing service.
On disconnect, timeout, failure or cancellation, release just this viewer in
`finally` or `async with`. Give remote leases an expiry so they also recover
from process failure.

## Implement a peer

Implement `Peer` structurally on your adapter. The peer owns its WebRTC engine,
its tracks and any SDP restrictions.

| Method | Contract |
| --- | --- |
| `events()` | Yield local `Offer`, `Answer`, `IceCandidate`, `IceComplete` and `ConnectionState` events in order. Finish the iterator to close signaling. |
| `await set_remote_description(description)` | Apply the browser's description. For an incoming offer, produce an answer through `events()`. |
| `await add_ice_candidate(candidate)` | Apply the browser's candidate. `None` ends remote gathering. |

The peer offers by default. Set `offerer="browser"` for an answering backend.
`audio` and `video` describe the peer's intended directions (`sendonly`,
`recvonly`, `sendrecv` or the default `inactive`). The peer must enforce them.
Report `ConnectionState.CONNECTED` from the engine once connected.
Give engine calls a shorter timeout than the connection. Errors they raise,
including `TimeoutError`, close signaling with 1011 and reach the server log.
The connection timeout also bounds recovery from
`disconnected`. Open a new session after failure. This version supports one
offer/answer exchange per connection.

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
    integrations=[WebRTC(ice_servers=ice_servers, connection_timeout_seconds=15)],
).build(FastAPI())
```

Configure the external peer separately. ICE selects the path. TURN over TLS
on port 443 can still be blocked by HTTPS-only proxies. There is no media
fallback through Canon.

Use WSS in production. The [browser example](../examples/webrtc/index.html)
shows the JSON text messages. The server sends `type: "session"` first with
`iceServers`, `offerer`, `audio` and `video`. Pass `iceServers` to
`RTCPeerConnection`. Exchange `offer` and `answer` messages with an `sdp` field.
Send `candidate` messages with the fields of `RTCIceCandidate.toJSON()`, then
`ice_complete` when gathering finishes. Canon queues early candidates until
the corresponding description. Only the server sends `state` messages.

Browser frames are limited to 128 KiB. Each side can send 256 ICE messages
including completion. Binary frames close with 1003, malformed or out-of-order
messages with 1002, oversized frames with 1009 and excess ICE messages with 1008.
Credential expiry closes with 1008, connection timeout with 1013 and peer failure
with 1011. Keep signaling open for the lifetime of the subscription.

---

Previous: [10. Observability](10-observability.md) · [Learning path](README.md) · Next: [12. MCP](12-mcp.md)
