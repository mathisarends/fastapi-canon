from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.structure import Report, analyze_structure

_IMPORTS = """\
from http import HTTPStatus
from fastapi import Response, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi_canon import CanonResponse, Router
from contracts import NAMES, TOTAL, pdf
router = Router()
"""
_CONTRACTS = """
from fastapi_canon import CanonResponse
TOTAL = "X-Total"
NAMES = ["X-Total", "ETag"]
pdf = CanonResponse.binary("application/pdf", headers={"etag": {}, TOTAL: {}})
"""


def _scan(root: Path, body: str) -> Report:
    (root / "contracts.py").write_text(_CONTRACTS, encoding="utf-8")
    (root / "routes.py").write_text(_IMPORTS + dedent(body), encoding="utf-8")
    policy = Policy((root,))
    return analyze_structure(
        policy, policy.enabled(["routing/undocumented-response-header"]), root
    )


def _reported(report: Report) -> list[tuple[int, str]]:
    offset = _IMPORTS.count("\n")
    return [
        (item.line - offset, item.message.split()[1]) for item in report.diagnostics
    ]


def test_reports_each_undocumented_header_where_it_is_set(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        """\
        @router.get("/file", response=CanonResponse.binary("video/mp4"))
        async def download(missing: bool) -> Response:
            if missing:
                return Response(b"", headers={"Content-Disposition": "inline"})
            return Response(
                b"",
                headers={
                    "content-disposition": "attachment",
                    "X-Frames": "2",
                },
            )
        @router.get("/path", response=pdf)
        def path() -> FileResponse:
            return FileResponse(
                "plan.pdf",
                filename="plan.pdf",
                headers={"ETag": "1", "x-total": "2"},
            )
        @router.post("/", response=CanonResponse.json(status=201))
        def create(response: Response) -> int:
            response.headers["Location"] = "/1"
            response.headers[TOTAL] = "1"
            return 1
        @router.get("/stream", response=CanonResponse.stream("text/csv", headers=NAMES))
        def stream() -> StreamingResponse:
            response = StreamingResponse(rows(), status_code=status.HTTP_200_OK)
            response.headers["X-Rows"] = "3"
            return response
        """,
    )
    assert {item.severity for item in report.diagnostics} == {"warning"}
    assert _reported(report) == [
        (4, "Content-Disposition"),
        (9, "X-Frames"),
        (16, "Content-Disposition"),
        (21, "Location"),
        (22, "X-Total"),
        (27, "X-Rows"),
    ]


def test_transport_cache_and_security_headers_need_no_declaration(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        """
        @router.get("/", response=CanonResponse.stream("text/csv"))
        def rows() -> StreamingResponse:
            return StreamingResponse(
                read(),
                headers={
                    "Content-Type": "text/csv",
                    "content-length": "3",
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "X-Accel-Buffering": "no",
                },
            )
        """,
    )
    assert report.diagnostics == ()


@pytest.mark.parametrize(
    "options",
    [
        pytest.param("", id="no-canon-response"),
        pytest.param("response=contract", id="unresolved-response"),
        pytest.param(
            "response=CanonResponse.binary('a/b', headers=names())",
            id="unresolved-headers",
        ),
        pytest.param(
            "response=CanonResponse.binary('a/b', headers=[*NAMES, 'X-A'])",
            id="expanded-headers",
        ),
        pytest.param(
            "response=CanonResponse.binary('a/b', **options)", id="expanded-response"
        ),
        pytest.param(
            "response=CanonResponse.binary('a/b'), responses={206: partial}",
            id="responses",
        ),
        pytest.param(
            "response=CanonResponse.binary('a/b'), openapi_extra=extra",
            id="openapi-extra",
        ),
        pytest.param(
            "response=CanonResponse.binary('a/b', status=206)", id="other-status"
        ),
    ],
)
def test_contracts_that_may_document_the_header_are_left_alone(
    tmp_path: Path, options: str
) -> None:
    report = _scan(
        tmp_path,
        f"""
        @router.get("/", {options})
        def read() -> Response:
            return Response(b"", HTTPStatus.OK, headers={{"X-Frames": "2"}})
        """,
    )
    assert report.diagnostics == ()


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            """
            def read(response: Response, name: str) -> int:
                response.headers[name] = "1"
                response.headers[f"X-{name}"] = "1"
                return 1
            """,
            id="dynamic-names",
        ),
        pytest.param(
            """
            def read(TOTAL: str) -> Response:
                return Response(b"", headers={TOTAL: "1", **shared})
            """,
            id="shadowed-constant",
        ),
        pytest.param(
            """
            def read(response: Response) -> Response:
                response.headers["X-Frames"] = "2"
                return JSONResponse(1)
            """,
            id="replaced-response",
        ),
        pytest.param(
            """
            def read() -> int:
                upstream = Response()
                upstream.headers["X-Frames"] = "2"
                return len(upstream.headers)
            """,
            id="unsent-response",
        ),
        pytest.param(
            """
            def read(response: Response) -> None:
                response.status_code = 304
                response.headers["X-Frames"] = "2"
            """,
            id="changed-status",
        ),
        pytest.param(
            """
            def read() -> FileResponse:
                return FileResponse("plan.pdf", filename=None)
            """,
            id="unnamed-file",
        ),
    ],
)
def test_headers_outside_the_declared_response_are_ignored(
    tmp_path: Path, body: str
) -> None:
    decorator = '\n@router.get("/", response=CanonResponse.json())'
    report = _scan(tmp_path, decorator + dedent(body))
    assert report.diagnostics == ()
