from collections.abc import Iterable, Set

from fastapi_canon.codegen import TargetConfig
from fastapi_canon.codegen.identifiers import python_identifier
from fastapi_canon.codegen.models import AUTH_TYPES, websocket_types
from fastapi_canon.codegen.openapi import PythonModels
from fastapi_canon.codegen.problems import python_problem_runtime, websocket_errors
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


class PythonTransports:
    def __init__(self) -> None:
        self.files = {"problem.py": python_problem_runtime()}
        self.methods: list[PythonMethod] = []
        self.flags: set[str] = set()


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
    if any(operation.envelope for operation in contract.operations):
        transports.flags.add("sse_envelope")
    exports = _stream_exports(transports.flags)
    files["__init__.py"] = (
        "from .client import Client\n"
        f"from .runtime import {', '.join(exports)}\n\n"
        f"__all__ = {['Client', *exports]!r}\n"
    )
    files.pop("problem.py", None)
    for name, text in files.items():
        if name == "runtime.py":
            text = text.replace("from .problem import (", "from ..problem import (")
            if any(operation.http_problems for operation in contract.operations):
                text = text.replace("    PROBLEMS,\n", "").replace(
                    "from ..problem import (",
                    "from ..registry import PROBLEMS\nfrom ..problem import (",
                )
        if name.endswith("/api.py"):
            text = text.replace(
                " import models as Models", ". import contracts as Models"
            )
        if name.endswith("/__init__.py") and "from .api import" in text:
            client = text.split()[-1]
            text = f'from .api import {client}\n\n__all__ = ["{client}"]\n'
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


def transport_exports(flags: Set[str]) -> dict[str, tuple[str, ...]]:
    problems = (*_ROOT, "HttpError") if flags & {"http", "webrtc"} else _ROOT
    return {"auth": tuple(sorted(AUTH_TYPES)), "problem": problems}


def protocol_exports(
    flags: Set[str], webrtc_errors: Iterable[str]
) -> dict[str, tuple[str, ...]]:
    groups: dict[str, tuple[str, ...]] = {}
    if "webrtc" in flags:
        groups["webrtc"] = ("SignalingPeer", *webrtc_errors)
    if "sse" in flags:
        groups["sse"] = _stream_exports(flags)
    if "websocket" in flags:
        groups["websocket"] = (
            "WebSocketOptions",
            "WebSocketAdapter",
            "WebSocketStateHandler",
            *websocket_types(dedicated_only="dedicated_only" in flags),
            *websocket_errors(flags),
            "WebSocketStreamValidationError",
        )
    return groups


def _stream_exports(flags: Set[str]) -> tuple[str, ...]:
    names = ("EventStreamError", "EventStreamParseError", "RequestOptions")
    return ("Event", *names) if "sse_envelope" in flags else names
