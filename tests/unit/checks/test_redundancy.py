from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks.contracts import analyze_error_contracts
from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.structure import analyze_structure

_ERRORS = """
from fastapi_canon.error import Conflict, NotFound, Unavailable
class Down(Exception): ...
class Missing(Exception): ...
class Taken(Exception): ...
UNAVAILABLE = Unavailable(Down)
MISSING = NotFound(Missing)
TAKEN = Conflict(Taken)
COMMON = (UNAVAILABLE, MISSING)
"""


def _messages(root: Path, files: dict[str, str], rule: str) -> dict[str, str]:
    for name, body in {"errors.py": _ERRORS, **files}.items():
        (root / name).write_text(dedent(body), encoding="utf-8")
    policy = Policy((root,))
    report = analyze_structure(policy, policy.enabled([rule]), root)
    return {f"{item.path}:{item.line}": item.message for item in report.diagnostics}


def test_shared_raises_compares_every_transport_and_module(tmp_path: Path) -> None:
    files = {
        "router.py": """
            import errors
            from errors import COMMON
            from fastapi_canon import Router
            router = Router(tags=["jobs"])
            mcp = router.mcp
            @router.get("/jobs", raises=COMMON)
            async def jobs() -> int: ...
            @router.sse.get("/events", raises=[*COMMON, errors.TAKEN])
            async def events(): ...
            @router.ws.method(raises=[errors.MISSING, errors.UNAVAILABLE])
            async def rename() -> None: ...
            @router.socket("/live", raises=COMMON)
            async def live() -> None: ...
            @router.webrtc("/video", raises=COMMON)
            async def video(): ...
            @router.websocket("/native")
            async def native() -> None: ...
            @mcp.tool(raises=COMMON)
            async def count() -> int: ...
        """,
        "more.py": """
            from errors import COMMON
            from fastapi_canon import Feature
            from router import mcp, router
            @mcp.prompt(raises=COMMON)
            async def review() -> str: ...
            async def cancel() -> None: ...
            router.delete("/jobs", raises=COMMON)(cancel)
            feature = Feature(name="jobs", routers=[router])
        """,
    }
    assert _messages(tmp_path, files, "redundancy/shared-raises") == {
        "router.py:5": "Every operation declares errors.MISSING, errors.UNAVAILABLE. "
        "Move it to the router's raises=."
    }


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
            router = Router()
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            """,
            id="one-operation",
        ),
        pytest.param(
            """
            router = Router()
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.mcp.tool()
            async def b() -> int: ...
            """,
            id="not-shared",
        ),
        pytest.param(
            """
            router = Router(raises=[*errors.COMMON])
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.get("/b", raises=[errors.MISSING])
            async def b() -> int: ...
            """,
            id="on-the-router",
        ),
        pytest.param(
            """
            router = Router()
            parent = Router(raises=errors.COMMON, include=[router])
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.get("/b", raises=[errors.MISSING])
            async def b() -> int: ...
            """,
            id="on-an-ancestor",
        ),
        pytest.param(
            """
            router = Router()
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.get("/b", raises=[errors.MISSING, *extra()])
            async def b() -> int: ...
            """,
            id="unresolved-raises",
        ),
        pytest.param(
            """
            router = Router(include=[Router()])
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.get("/b", raises=[errors.MISSING])
            async def b() -> int: ...
            """,
            id="included-router",
        ),
        pytest.param(
            """
            router = Router()
            router.include_router(Router())
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.get("/b", raises=[errors.MISSING])
            async def b() -> int: ...
            """,
            id="include-router-call",
        ),
        pytest.param(
            """
            router = Router()
            @router.get("/a", raises=[errors.MISSING])
            async def a() -> int: ...
            @router.get("/b", raises=[errors.MISSING])
            async def b() -> int: ...
            def register(handler) -> None:
                router.get("/c")(handler)
            """,
            id="dynamic-operation",
        ),
        pytest.param(
            """
            router = Router(websocket=WebSocket("/rpc"))
            @router.ws.method(raises=[errors.MISSING])
            async def a() -> int: ...
            @router.ws.method(raises=[errors.MISSING])
            async def b() -> int: ...
            """,
            id="own-connection",
        ),
    ],
)
def test_shared_raises_stays_silent_when_the_move_is_unsafe(
    tmp_path: Path, source: str
) -> None:
    header = "import errors\nfrom fastapi_canon import Router, WebSocket\n"
    files = {"router.py": header + dedent(source)}
    assert _messages(tmp_path, files, "redundancy/shared-raises") == {}


def test_mcp_operation_on_a_route_shares_the_errors_of_the_route(
    tmp_path: Path,
) -> None:
    source = """
        import errors
        from fastapi_canon import Router
        router = Router()
        mcp = router.mcp
        @router.get("/a", raises=[errors.MISSING])
        @mcp.tool()
        async def a() -> int: ...
        @router.get("/b", raises=[errors.MISSING])
        async def b() -> int: ...
    """
    assert _messages(tmp_path, {"router.py": source}, "redundancy/shared-raises") == {
        "router.py:4": "Every operation declares errors.MISSING. "
        "Move it to the router's raises=."
    }


def test_moving_shared_errors_keeps_the_error_analysis(tmp_path: Path) -> None:
    source = """
        import errors
        from fastapi_canon import Router
        router = Router(ROUTER)
        mcp = router.mcp
        @router.get("/a", raises=[OPERATION])
        async def a() -> int:
            raise errors.Down
        @mcp.tool(raises=[OPERATION errors.MISSING])
        async def b() -> int:
            if await a():
                raise errors.Taken
            raise errors.Missing
    """
    before = source.replace("ROUTER)", ")").replace("OPERATION", "errors.UNAVAILABLE,")
    after = source.replace("ROUTER)", "raises=[errors.UNAVAILABLE])").replace(
        "OPERATION", ""
    )
    assert _messages(tmp_path, {"router.py": before}, "redundancy/shared-raises")
    expected = _error_analysis(tmp_path)
    assert [name for name, _, found in expected if found] == ["router.b"]
    assert not _messages(tmp_path, {"router.py": after}, "redundancy/shared-raises")
    assert _error_analysis(tmp_path) == expected


def _error_analysis(root: Path) -> list[tuple[str, str, list[tuple[str, str]]]]:
    return [
        (
            operation.function,
            operation.transport,
            [(item.code, item.message) for item in operation.diagnostics],
        )
        for operation in analyze_error_contracts([root]).operations
    ]


@pytest.mark.parametrize(
    ("keyword", "group", "other", "rule"),
    [
        ("raises", "errors.COMMON", "errors.TAKEN", "redundancy/error"),
        ("requires", "gates.COMMON", "gates.admin", "redundancy/gate"),
    ],
)
def test_declarations_repeated_from_the_router_are_found_in_named_groups(
    tmp_path: Path, keyword: str, group: str, other: str, rule: str
) -> None:
    files = {
        "gates.py": """
            from fastapi_canon import gate
            @gate()
            def signed_in() -> bool: ...
            @gate()
            def admin() -> bool: ...
            COMMON = (signed_in,)
        """,
        "router.py": f"""
            import errors, gates
            from fastapi_canon import Router
            router = Router({keyword}={group})
            @router.get("/a", {keyword}=[{other}, *{group}])
            async def a() -> int: ...
            @router.get("/b", {keyword}=[{other}])
            async def b() -> int: ...
        """,
    }
    assert list(_messages(tmp_path, files, rule)) == ["router.py:5"]


@pytest.mark.parametrize(
    ("router", "paths", "prefix"),
    [
        pytest.param(
            "Router()",
            ["/browser/downloads", "/browser/downloads", "/browser/downloads/{id}"],
            "/browser/downloads",
            id="new-prefix",
        ),
        pytest.param(
            "Router(prefix='/teams')",
            ["/{team}/jobs", "/{team}/jobs/{id}", "/{team}/members"],
            "/teams/{team}",
            id="extended-prefix",
        ),
        pytest.param("Router()", ["/jobs/", "/jobs/", "/jobs/"], "/jobs", id="slash"),
    ],
)
def test_path_prefix_reports_the_longest_shared_segments(
    tmp_path: Path, router: str, paths: list[str], prefix: str
) -> None:
    operations = "".join(
        f"@router.get({path!r})\nasync def op{index}() -> int: ...\n"
        for index, path in enumerate(paths)
    )
    source = f"""from fastapi_canon import Router
router = {router}
{operations}
@router.mcp.resource("jobs://all")
async def resource() -> str: ...
@router.ws.stream()
async def changes(): ...
"""
    messages = _messages(tmp_path, {"router.py": source}, "redundancy/path-prefix")
    assert messages == {
        "router.py:2": f"Set prefix={prefix!r} on the router and drop the shared part "
        "from each path."
    }


def test_path_prefix_leaves_a_path_for_webrtc(tmp_path: Path) -> None:
    source = """
        from fastapi_canon import Router
        router = Router()
        @router.webrtc("/rooms/live")
        async def live(): ...
        @router.socket("/rooms/live/chat")
        async def chat() -> None: ...
        @router.stream("/rooms/live/audio")
        async def audio(): ...
    """
    messages = _messages(tmp_path, {"router.py": source}, "redundancy/path-prefix")
    assert [message.split()[1] for message in messages.values()] == ["prefix='/rooms'"]


@pytest.mark.parametrize(
    ("router", "paths"),
    [
        pytest.param("Router()", ["'/jobs'", "'/jobs/{id}'"], id="two-operations"),
        pytest.param("Router()", ["'/jobs'", "'/jobs/a'", "'/jobset'"], id="segments"),
        pytest.param(
            "Router()", ["'/{id}/a'", "'/{id}/b'", "'/{job_id}/c'"], id="parameters"
        ),
        pytest.param("Router()", ["'/a/b'", "'/a/c'", "PATH"], id="computed-path"),
        pytest.param(
            "Router(prefix=PATH)", ["'/a/b'", "'/a/c'", "'/a/d'"], id="computed-prefix"
        ),
        pytest.param(
            "Router(include=[Router()])", ["'/a/b'", "'/a/c'", "'/a/d'"], id="include"
        ),
        pytest.param(
            "Router(websocket=WebSocket('/rpc'))",
            ["'/a/b'", "'/a/c'", "'/a/d'"],
            id="own-connection",
        ),
    ],
)
def test_path_prefix_stays_silent_without_a_safe_shared_prefix(
    tmp_path: Path, router: str, paths: list[str]
) -> None:
    operations = "".join(
        f"@router.get({path})\nasync def op{index}() -> int: ...\n"
        for index, path in enumerate(paths)
    )
    source = (
        "from fastapi_canon import Router, WebSocket\n"
        f"PATH = '/a/d'\nrouter = {router}\n{operations}"
    )
    assert _messages(tmp_path, {"router.py": source}, "redundancy/path-prefix") == {}
