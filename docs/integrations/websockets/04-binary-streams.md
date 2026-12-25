# Binary streams

Binary streams carry raw bytes on their own WebSocket, for example audio, video
frames or uploads.

The handler's signature determines the direction:

| Handler | Direction |
|---|---|
| async generator returning `AsyncIterator[bytes]` | `server-to-client` |
| async function injecting `BinaryOutput` | `server-to-client`, push-based |
| async function injecting `BinaryInput` | `client-to-server` |
| async function injecting both | `bidirectional` |

## Define and mount a binary stream

```python
from collections.abc import AsyncIterator

from fastapi_canon import Inject, Router


class FrameSource:
    async def frames(self) -> AsyncIterator[bytes]:
        yield b"frame"


router = Router(prefix="/projects", namespace="media")


@router.stream(
    "/{project_id}/preview", media_type="image/jpeg", summary="Live preview frames."
)
async def preview(source: Inject[FrameSource]) -> AsyncIterator[bytes]:
    async for frame in source.frames():
        yield frame
```

The binary stream is named `media.preview`. `@router.stream(path)` accepts the connection options of
`WebSocket`, such as `requires=` and `limits=`.

## Receive and send frames

Inject `BinaryInput` to receive frames and `BinaryOutput` to send them at any time:

```python
import asyncio

from fastapi_canon.websockets import BinaryInput, BinaryOutput


uploads = Router(namespace="uploads")


@uploads.stream("/audio", input_media_type="audio/pcm")
async def audio(
    frames: Inject[BinaryInput],
    store: Inject[RecordingStore],
) -> None:
    async with store.open() as recording:
        async for frame in frames:
            await recording.write(frame)


@router.stream("/talk", media_type="audio/opus", input_media_type="audio/pcm")
async def talk(
    frames: Inject[BinaryInput],
    output: Inject[BinaryOutput],
    voice: Inject[VoiceService],
) -> None:
    async with asyncio.TaskGroup() as group:
        group.create_task(voice.consume(frames))
        async for chunk in voice.replies():
            await output.send(chunk)
```

- These handlers are regular async functions. Use `await output.send(frame)`
  instead of `yield`.
- The loop over `BinaryInput` ends when the client finishes its input. You can keep
  sending until the handler returns.
- `output.send()` waits for slow clients. You decide whether to drop frames.
- Each message is one frame. Canon adds no framing, so put metadata such as
  sequence numbers in your own header.

For a single read, catch `InputEnded` when the client finishes without a
further frame. The output side can still send a reply.

```python
from fastapi_canon.websockets import BinaryInput, InputEnded


async def first_frame(frames: BinaryInput) -> bytes | None:
    try:
        return await frames.receive()
    except InputEnded:
        return None
```

## Path variables

Other handler parameters are path variables. Canon validates them before accepting
the WebSocket:

```python
@router.stream(
    "/v1/voice-sessions/{voice_session_id}/media",
    media_type="audio/pcm",
    input_media_type="audio/pcm",
)
async def media(
    voice_session_id: UUID,
    frames: Inject[BinaryInput],
    output: Inject[BinaryOutput],
) -> None: ...
```

Use scalar types such as `str`, `int`, `UUID` or an `Enum`. An invalid value rejects
the handshake with 404.

## Query inputs

Read query parameters in a [gate](../../05-composition.md#access-gates):

```python
@gate()
def preview_options(
    quality: Annotated[Quality, Query()] = Quality.LOW,
) -> PreviewOptions:
    return PreviewOptions(quality)


@router.stream("/preview", media_type="image/jpeg", requires=preview_options)
async def preview(options: Inject[PreviewOptions]) -> AsyncIterator[bytes]: ...
```

Generated clients accept them with the path variables, such as
`client.media.preview(quality="high")`. Set `include_in_schema=False` on `Query()` to
leave one out.

## Lifecycle

The socket closes when the handler finishes. If the client disconnects, Canon
cancels the handler and runs its `finally` blocks.

| Situation | Close code |
| --- | --- |
| The handler finished | 1000 |
| Unexpected message, such as input on an output-only binary stream | 1002 |
| An error in `raises=` | [The code for its status](03-connections-and-lifecycle.md#report-connection-failures) |
| Frame over `Limits.max_message_bytes` | 1009 |
| Any other exception | 1011 |

A client finishes an upload with the text message `{"type":"end"}`. A disconnect
before that means that the upload was aborted.

When your handler is slow, Canon stops reading after `Limits.max_queue_size` frames.
Memory stays bounded and the client slows down.

## Exclusive ownership

To allow only one connection per resource, claim it with `async with` inside the
handler:

```python
from collections.abc import AsyncGenerator


class MediaOwners:
    def __init__(self) -> None:
        self._owners: set[UUID] = set()
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def claim(self, key: UUID) -> AsyncGenerator[bool, None]:
        async with self._lock:
            claimed = key not in self._owners
            self._owners.add(key)
        try:
            yield claimed
        finally:
            if claimed:
                self._owners.discard(key)


@router.stream("/voice-sessions/{voice_session_id}/media", media_type="audio/pcm")
async def media(
    voice_session_id: UUID,
    frames: Inject[BinaryInput],
    output: Inject[BinaryOutput],
    connection: Inject[Connection],
    owners: Inject[MediaOwners],
) -> None:
    async with owners.claim(voice_session_id) as claimed:
        if not claimed:
            await connection.close(
                ConnectionClose.POLICY_VIOLATION,
                reason="Voice session already has a media owner",
            )
            return
        ...
```

Provide `MediaOwners` in APP scope. This refusal happens after the handshake, and
generated clients raise `WebSocketRefusedError`. To reject the handshake itself, use a
[gate](../../20-routers.md#protect-websocket-operations).

## Contract and generated clients

Generated clients offer each binary stream next to the methods:

```python
async with MediaClient("https://api.example.com") as client:
    async with client.media.preview() as frames:
        async for frame in frames:
            render(frame)
```

Leaving the block closes the binary stream. To keep it open across calls, enter it on an
`AsyncExitStack`.

In TypeScript:

```ts
await using client = createClient({ baseUrl: "https://api.example.com" });
await using frames = await client.media.preview();

for await (const frame of frames) {
  render(frame);
}
```

Pass path variables to the method, such as
`client.voice.media(voice_session_id=...)`.

### Upload

Leaving the block normally finishes the upload. Leaving it with an exception aborts
it:

```python
async with client.uploads.audio() as upload:
    async for pcm in microphone.frames():
        await upload.send(pcm)
```

In TypeScript, await `upload.end()` before disposal. Both clients wait up to
30 seconds. To wait without a limit, use `await upload.end(timeout_seconds=None)`
in Python or `await upload.end({ timeoutMs: null })` in TypeScript.

Only a normal server close (`1000`) confirms the upload. A local abort raises
`WebSocketClosedError`. A peer going away (`1001`) raises `WebSocketFailedError`.

### Send and receive

A bidirectional binary stream can do both. End your input with `end_input()`:

```python
async with client.voice.media(voice_session_id=session_id) as media:
    async with asyncio.TaskGroup() as group:
        group.create_task(pump_microphone(media))
        async for chunk in media:
            speaker.play(chunk)


async def pump_microphone(media: BinaryChannel) -> None:
    async for pcm in microphone.frames():
        await media.send(pcm)
    await media.end_input()
```

### Binary stream errors

| Error | Meaning |
| --- | --- |
| `WebSocketRefusedError` | The server closed with 1008 |
| `WebSocketFailedError` | Read `code`, `reason` and `close_code` / `closeCode`. |
| `WebSocketClosedError` | `receive()` after a normal close. Loops just end. |
| `BinaryStreamTimeoutError` | `end()` took too long |
| `WebSocketOpenerError` | A custom transport has no usable `stream_opener` / `streamOpener` |

[Back to documentation](../../04-websockets.md)
