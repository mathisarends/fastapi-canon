from itertools import chain
from typing import Any

from fastapi_canon.codegen.generators import TargetConfig
from fastapi_canon.codegen.python_http import PythonMethod
from fastapi_canon.codegen.sdk_models import SdkModels
from fastapi_canon.sse.codegen.diagnostics import (
    GenerationDiagnostic,
    emit_diagnostics,
)
from fastapi_canon.sse.codegen.ir import Contract, build_ir
from fastapi_canon.sse.codegen.names import python_identifier
from fastapi_canon.sse.codegen.openapi import is_event_stream, resolve_ref
from fastapi_canon.sse.codegen.python import (
    STRING_FORMATS,
    PythonModels,
    generate_python,
)

_PROBLEM_EXPORTS = (
    "Problem",
    "ProblemError",
    "ProtocolError",
    "TransportError",
    "parse_problem",
)


def stream_contract(document: dict[str, Any]) -> Contract:
    if _streams_events(document):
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
        self.rpc_exports: dict[str, str] = {}

    def streams(
        self, target: TargetConfig, contract: Contract, models: PythonModels
    ) -> None:
        if not contract.operations:
            self.files["models.py"] = models.render()
            return
        self.flags.add("sse")
        files = generate_python(
            contract,
            http_client=target.http_client,
            models=models,
            app_package=target.package,
        )
        self.files["models.py"] = files.pop("models.py")
        files["models.py"] = _exports(
            f"{target.package}.models", tuple(sorted(models.declarations))
        )
        files["problem.py"] = _exports(f"{target.package}.problem", _PROBLEM_EXPORTS)
        for name, text in files.items():
            self.files[f"sse/{name}"] = text
        for operation in contract.operations:
            path = tuple(map(python_identifier, (*operation.group, operation.name)))
            self.methods.append(
                PythonMethod(
                    source="sse:" + operation.operation_id,
                    path=path,
                    binding=f"ctx.stream(ctx.sse.{'.'.join(path)})",
                )
            )

    def rpc(
        self,
        target: TargetConfig,
        document: dict[str, Any],
        *,
        models: PythonModels,
        catalog: SdkModels,
    ) -> None:
        from fastapi_canon.websockets.codegen import (
            PythonClientOptions,
        )
        from fastapi_canon.websockets.codegen import (
            build_ir as rpc_ir,
        )
        from fastapi_canon.websockets.codegen.ir import (
            BinaryStreamDecl,
            NotificationDecl,
            RouteDecl,
            SocketDecl,
            connect_variables,
        )
        from fastapi_canon.websockets.codegen.names import pascal_case
        from fastapi_canon.websockets.codegen.python import (
            python_path,
            render_files,
        )

        ir = rpc_ir(catalog.transport_document(document, rpc=True))
        if not (ir.operations or ir.notifications or ir.binary_streams or ir.sockets):
            return
        if not ir.servers and not ir.dedicated_only:
            raise ValueError("The app SDK needs a server in the OpenRPC contract")
        self.flags.add("rpc")
        if ir.dedicated_only:
            self.flags.add("dedicated_only")
        if any(v.name == "baseUrl" for v in connect_variables(ir)):
            self.flags.add("rpc_base")
        shared = frozenset(models.declarations.keys() & catalog.rpc_names().keys())
        files = render_files(
            ir,
            PythonClientOptions(
                package=target.package + ".rpc",
                client_name="RpcClient",
                with_transport="websocket",
            ),
            shared_models=shared,
        )
        files["internal/problem.py"] = _exports(
            f"{target.package}.problem", _PROBLEM_EXPORTS
        )
        for name, text in files.items():
            self.files[f"rpc/{name}"] = text
        self.rpc_exports = {
            d.name: pascal_case(d.name) for d in ir.declarations if d.name not in shared
        }
        for op in chain[RouteDecl | NotificationDecl | BinaryStreamDecl | SocketDecl](
            ir.operations, ir.notifications, ir.binary_streams, ir.sockets
        ):
            path = python_path(op)
            session: tuple[str, ...] = ()
            if isinstance(op, RouteDecl | NotificationDecl) and op.session:
                session = path[: len(op.session.split("."))]
                self.flags.add("sessions")
            self.methods.append(
                PythonMethod(
                    source="rpc:" + op.rpc_name,
                    path=path if len(path) > 1 else ("rpc", *path),
                    binding=("rpc." if session else "ctx.rpc.") + ".".join(path),
                    session=session,
                )
            )


def _exports(module: str, names: tuple[str, ...]) -> str:
    return "".join(f"from {module} import {name} as {name}\n" for name in names)


def _reported(item: GenerationDiagnostic) -> bool:
    return item.keyword != "format" or item.value not in STRING_FORMATS


def _streams_events(document: dict[str, Any]) -> bool:
    for item in document.get("paths", {}).values():
        for operation in resolve_ref(document, item).values():
            if isinstance(operation, dict) and _responds_with_events(
                document, operation
            ):
                return True
    return False


def _responds_with_events(document: dict[str, Any], operation: dict[str, Any]) -> bool:
    return any(
        is_event_stream(media)
        for status, response in operation.get("responses", {}).items()
        if status.startswith("2")
        for media in resolve_ref(document, response).get("content", {})
    )
