from pathlib import Path
from textwrap import dedent

from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.structure import Report, analyze_structure


def _scan(root: Path, files: dict[str, str]) -> Report:
    for name, body in files.items():
        (root / name).write_text(dedent(body), encoding="utf-8")
    policy = Policy((root,))
    return analyze_structure(
        policy, policy.enabled(["routing/prefer-buffered-body"]), root
    )


def test_joined_streams_resolve_aliases_and_the_limit_of_their_router(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "media.py": """
            from collections.abc import AsyncIterator
            from typing import Annotated
            from fastapi_canon import BinaryBody as Body
            WEBM = Body("video/webm")
            Chunks = AsyncIterator[bytes]
            type Video = Annotated[Chunks, WEBM]
            """,
            "routes.py": """\
            from collections.abc import AsyncIterator
            from typing import Annotated
            from fastapi_canon import BinaryBody, Router
            from media import Video
            router = Router()
            limited = Router(max_body_size=8)
            @router.put("/inline", max_body_size=8)
            async def inline(
                name: str,
                video: Annotated[AsyncIterator[bytes], BinaryBody("video/webm")],
            ) -> int:
                return len(b"".join([chunk async for chunk in video]))
            @limited.put("/alias", max_body_size=None)
            async def alias(*, video: "Video") -> int:
                return len(b"".join([chunk async for chunk in video]))
            """,
        },
    )
    assert [(item.line, item.severity) for item in report.diagnostics] == [
        (10, "note"),
        (14, "note"),
    ]


def test_streams_stay_when_a_buffered_body_would_not_work(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """
            from collections.abc import AsyncIterator
            from typing import Annotated
            from fastapi import Depends
            from fastapi_canon import BinaryBody, Router
            type Video = Annotated[AsyncIterator[bytes], BinaryBody("video/webm")]
            type Parsed = Annotated[AsyncIterator[bytes], Depends(parse)]
            router = Router()
            parent = Router(max_body_size=8)
            parent.include_router(router)
            @router.put("/parent-limit")
            @router.put("/no-limit", max_body_size=None)
            async def unlimited(video: Video) -> int:
                return len(b"".join([chunk async for chunk in video]))
            @parent.put("/dependency")
            async def dependency(video: Parsed) -> int:
                return len(b"".join([chunk async for chunk in video]))
            @parent.sse.put("/events")
            async def events(video: Video) -> AsyncIterator[int]:
                yield len(b"".join([chunk async for chunk in video]))
            """,
        },
    )
    assert report.diagnostics == ()
