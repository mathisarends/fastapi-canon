# Binary streams

Send audio, video frames or uploads as raw bytes on their own WebSocket.

## Define and mount a binary stream

```python
from collections.abc import AsyncIterator

from fastapi_canon import Inject, Router, public


class FrameSource:
    async def frames(self) -> AsyncIterator[bytes]:
        yield b"frame"


router = Router(prefix="/projects", namespace="media", requires=public)


@router.stream(
    "/{project_id}/preview", media_type="image/jpeg", summary="Live preview frames."
)
async def preview(source: Inject[FrameSource]) -> AsyncIterator[bytes]:
    async for frame in source.frames():
        yield frame
```

The signature sets the direction:

| Handler | Direction |
|---|---|
| async generator returning `AsyncIterator[bytes]` | `server-to-client` |
| async function injecting `BinaryOutput` | `server-to-client`, push-based |
| async function injecting `BinaryInput` | `client-to-server` |
| async function injecting both | `bidirectional` |

## Receive and send frames

```python
import asyncio

from fastapi_canon.websockets import BinaryInput, BinaryOutput


uploads = Router(namespace="uploads", requires=public)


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

- The loop over `BinaryInput` ends when the client finishes its input.
- `output.send()` waits for slow clients.
- Each message is one frame, without added framing.

Read a single frame:

```python
from fastapi_canon.websockets import BinaryInput, InputEnded


async def first_frame(frames: BinaryInput) -> bytes | None:
    try:
        return await frames.receive()
    except InputEnded:
        return None
```

## Path variables

Canon validates them before accepting the WebSocket. An invalid value answers 404.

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

Clients pass the declared type and percent-encode it:

```python
async with client.voice.media(voice_session_id=UUID(session_id)) as channel:
    ...
```

## Query inputs

Read them in a [gate](../15-authentication.md):

```python
@gate()
def preview_options(
    quality: Annotated[Quality, Query()] = Quality.LOW,
) -> PreviewOptions:
    return PreviewOptions(quality)


@router.stream("/preview", media_type="image/jpeg", requires=preview_options)
async def preview(options: Inject[PreviewOptions]) -> AsyncIterator[bytes]: ...
```

Python clients call `client.media.preview(quality=Quality.HIGH)`, TypeScript clients
`client.media.preview({ quality: "high" })`.

## Lifecycle

| Situation | Close code |
| --- | --- |
| The handler finished | 1000 |
| Unexpected message, such as input on an output-only binary stream | 1002 |
| An error in `raises=` | [The code for its status](03-connections-and-lifecycle.md#report-connection-failures) |
| Frame over `Limits.max_message_bytes` | 1009 |
| Any other exception | 1011 |

On disconnect, Canon cancels the handler and runs its `finally` blocks.

## Exclusive ownership

Allow one connection per resource. Provide `MediaOwners` in APP scope:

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

## Contract and generated clients

```python
async with MediaClient("https://api.example.com") as client:
    async with client.media.preview() as frames:
        async for frame in frames:
            render(frame)
```

```ts
await using client = createClient({ baseUrl: "https://api.example.com" });
await using frames = await client.media.preview();

for await (const frame of frames) {
  render(frame);
}
```

### Upload

```python
async with client.uploads.audio() as upload:
    async for pcm in microphone.frames():
        await upload.send(pcm)
```

Leaving the block finishes the upload, and an exception aborts it. In TypeScript, call
`await upload.end()` first. Only a server close with 1000 confirms the upload.

### Send and receive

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

[Back to documentation](../04-websockets.md)
