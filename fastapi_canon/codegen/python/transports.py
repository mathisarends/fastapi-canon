from typing import Any

from fastapi_canon.codegen.generators import TargetConfig
from fastapi_canon.codegen.http_contract import streams_events
from fastapi_canon.codegen.identifiers import python_identifier
from fastapi_canon.sse.codegen import (
    STRING_FORMATS,
    Contract,
    GenerationDiagnostic,
    PythonModels,
    build_ir,
    emit_diagnostics,
    generate_python,
)

from .http import PythonMethod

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


def stream_contract(document: dict[str, Any]) -> Contract:
    if streams_events(document):
        diagnostics: list[GenerationDiagnostic] = []
        contract = build_ir(document, diagnostics=diagnostics)
        reported = [item for item in diagnostics if _reported(item)]
        emit_diagnostics(reported)
        return contract
    return Contract((), (), ())


class PythonTransports:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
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
        transports.files["models.py"] = models.render()
        return
    transports.flags.add("sse")
    files = generate_python(
        contract,
        http_client=target.http_client,
        models=models,
        app_package=target.package,
    )
    transports.files["models.py"] = files.pop("models.py")
    files["models.py"] = exports(
        f"{target.package}.models", tuple(sorted(models.declarations))
    )
    files["problem.py"] = exports(f"{target.package}.problem", PROBLEM_EXPORTS)
    for name, text in files.items():
        transports.files[f"sse/{name}"] = text
    for operation in contract.operations:
        path = tuple(map(python_identifier, (*operation.namespace, operation.name)))
        transports.methods.append(
            PythonMethod(
                source="sse:" + operation.operation_id,
                path=path,
                binding=f"ctx.stream(ctx.sse.{'.'.join(path)})",
            )
        )


def exports(module: str, names: tuple[str, ...]) -> str:
    return "".join(f"from {module} import {name} as {name}\n" for name in names)


def _reported(item: GenerationDiagnostic) -> bool:
    return item.keyword != "format" or item.value not in STRING_FORMATS
