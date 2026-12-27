from collections.abc import Iterable, Set

from fastapi_canon.codegen import TargetConfig
from fastapi_canon.codegen.identifiers import python_identifier
from fastapi_canon.codegen.models import websocket_types
from fastapi_canon.codegen.openapi import PythonModels
from fastapi_canon.codegen.problems import python_problem_runtime, websocket_errors
from fastapi_canon.codegen.templating import python_import
from fastapi_canon.sse.codegen import Contract, generate_python

from .http import PythonMethod

_ROOT = (
    "ApiError",
    "ValidationIssue",
    "Problem",
    "ProblemError",
    "ProtocolError",
    "TransportError",
)
PROBLEM_EXPORTS = (
    "ApiError",
    "ValidationIssue",
    "close_error_code",
    "Problem",
    "ProblemError",
    "ProtocolError",
    "TransportError",
    "parse_problem",
)


class PythonTransports:
    def __init__(self) -> None:
        self.files = {"problem.py": python_problem_runtime()}
        self.methods: list[PythonMethod] = []
        self.flags: set[str] = set()
        self.websocket_errors: tuple[str, ...] = ()
        self.websocket_exports: dict[str, str] = {}


def stream_transport(
    transports: PythonTransports,
    target: TargetConfig,
    *,
    contract: Contract,
    models: PythonModels,
) -> None:
    if not contract.operations:
        if "openapi" in target.sdk_contracts or models.declarations:
            transports.files["models.py"] = models.render()
        return
    transports.flags.add("sse")
    files = generate_python(
        contract,
        http_client=target.http_client,
        models=models,
    )
    transports.files["models.py"] = files.pop("models.py")
    files["models.py"] = exports("..models", tuple(sorted(models.declarations)))
    files["problem.py"] = exports("..http_errors", ("PROBLEMS",)) + exports(
        "..problem", (*PROBLEM_EXPORTS, "HttpError", "problem_uri")
    )
    for name, text in files.items():
        transports.files[f"sse/{name}"] = text
    for operation in contract.operations:
        path = tuple(map(python_identifier, (*operation.namespace, operation.name)))
        transports.methods.append(
            PythonMethod(
                source="sse:" + operation.operation_id,
                path=path,
                binding=f"ctx.sse.{'.'.join(path)}",
            )
        )


def exports(module: str, names: tuple[str, ...]) -> str:
    return "".join(
        python_import(module, [f"{name} as {name}"]) + "\n" for name in sorted(names)
    )


def runtime_exports(
    flags: Set[str], errors: list[str], webrtc_errors: Iterable[str]
) -> dict[str, tuple[str, ...]]:
    groups: dict[str, tuple[str, ...]] = {"problem": _ROOT}
    if flags & {"http", "webrtc"}:
        groups["problem"] = (*_ROOT, "HttpError")
    if "http" in flags:
        groups["http_errors"] = tuple(errors)
    if "webrtc" in flags:
        groups["webrtc"] = ("SignalingPeer", *webrtc_errors)
    if "sse" in flags:
        groups["sse"] = ("RequestOptions", "EventStreamError", "EventStreamParseError")
    if "websocket" in flags:
        groups["websocket.client"] = (
            "WebSocketOptions",
            "WebSocketAdapter",
            "WebSocketStateHandler",
        )
        groups["websocket"] = (
            *websocket_types(dedicated_only="dedicated_only" in flags),
            *websocket_errors(flags),
            "WebSocketStreamValidationError",
        )
    return groups
