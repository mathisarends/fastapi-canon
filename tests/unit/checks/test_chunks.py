import ast
from textwrap import dedent

import pytest

from fastapi_canon.checks.chunks import only_joined


def _joins(body: str) -> bool:
    return only_joined(ast.parse(dedent(body)).body, "video")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            'await save(part.id, b"".join([chunk async for chunk in video]))',
            id="inline",
        ),
        pytest.param(
            """
            chunks: list[bytes] = [chunk async for chunk in video]
            data = b"".join(chunks)
            return await save(data, size=len(data))
            """,
            id="named-chunks",
        ),
        pytest.param(
            """
            chunks = []
            async for chunk in video:
                chunks.append(chunk)
            await save(b"".join(chunks))
            """,
            id="append",
        ),
        pytest.param(
            """
            data = bytearray()
            async for chunk in video:
                data.extend(chunk)
            return data.hex()
            """,
            id="extend",
        ),
        pytest.param(
            """
            data = b""
            async for chunk in video:
                data += chunk
            if len(data) > limit:
                raise TooLarge
            """,
            id="augmented-assignment",
        ),
    ],
)
def test_reading_every_chunk_into_one_buffer_is_a_join(body: str) -> None:
    assert _joins(body)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            """
            data = bytearray()
            async for chunk in video:
                digest.update(chunk)
                data.extend(chunk)
            """,
            id="hash-per-chunk",
        ),
        pytest.param(
            """
            data = bytearray()
            async for chunk in video:
                data.extend(chunk)
                if len(data) > limit:
                    break
            """,
            id="early-exit",
        ),
        pytest.param(
            'data = b"".join([chunk async for chunk in video if chunk != b"ping"])',
            id="filtered-chunks",
        ),
        pytest.param(
            'data = b"".join([decode(chunk) async for chunk in video])',
            id="transformed-chunks",
        ),
        pytest.param(
            'data = b"\\n".join([chunk async for chunk in video])', id="separator"
        ),
        pytest.param(
            """
            chunks = [chunk async for chunk in video]
            await save(b"".join(chunks), parts=len(chunks))
            """,
            id="second-use-of-chunks",
        ),
        pytest.param(
            """
            chunks = []
            async for chunk in video:
                chunks.append(chunk)
            await save(b"".join(chunks), last=chunk)
            """,
            id="last-chunk",
        ),
        pytest.param("await save(video)", id="forwarded-stream"),
        pytest.param(
            """
            data = b"".join([chunk async for chunk in video])
            await drain(video)
            """,
            id="second-use-of-stream",
        ),
        pytest.param(
            """
            data = bytearray()
            async for chunk in video:
                data.extend(chunk)
            data[0:4] = header
            """,
            id="mutated-buffer",
        ),
        pytest.param(
            """
            data = bytearray()
            async for chunk in video:
                data.extend(chunk)
            data.extend(trailer)
            """,
            id="extended-buffer",
        ),
        pytest.param(
            """
            await recordings.require(recording_id)
            data = b"".join([chunk async for chunk in video])
            """,
            id="work-before-reading",
        ),
        pytest.param(
            """
            if resumed:
                return
            data = b"".join([chunk async for chunk in video])
            """,
            id="return-before-reading",
        ),
        pytest.param(
            """
            async with timeout(10):
                data = b"".join([chunk async for chunk in video])
            """,
            id="read-inside-a-block",
        ),
    ],
)
def test_other_uses_of_a_stream_are_not_a_join(body: str) -> None:
    assert not _joins(body)
