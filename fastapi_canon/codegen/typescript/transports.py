from urllib.parse import unquote

from fastapi_canon.codegen.identifiers import typescript_identifier as identifier
from fastapi_canon.codegen.schema_emitter import SharedModels

from .layout import BODY_INDENT, Code, call
from .operations import Argument, SdkOperation, operation_doc
from .schema import SchemaTypes

MODELS = "../../models.js"
SIGNAL = "Resource.context(this).signal(options?.signal)"


class Transports:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.operations: list[SdkOperation] = []
        self.flags: set[str] = set()
        self.websocket_errors: tuple[str, ...] = ()


def sse_transport(result: Transports, types: SchemaTypes) -> None:
    from fastapi_canon.sse.codegen import (
        build_ir,
        generate_typescript,
        input_name,
    )

    names: dict[str, str] = {}
    document = types.models.transport_document(types.document)
    ir = build_ir(document, target="typescript", component_names=names, wire_names=True)
    exports = {
        local: unquote(ref.split("/", 3)[-1]).replace("~1", "/").replace("~0", "~")
        for ref, local in names.items()
        if len(unquote(ref).split("/")) == 4
    }
    files = generate_typescript(
        ir, shared_models=SharedModels(module=MODELS, names=exports)
    )
    files["transport/errors.ts"] = 'export * from "../../http-errors.js";\n'
    files["transport/problem.ts"] = 'export * from "../../problem.js";\n'
    include_runtime(result, "sse", files)
    for op in ir.operations:
        path = (*map(identifier, op.namespace), op.name)
        arguments = []
        if op.parameters or op.body:
            required = any(p.required for p in op.parameters) or (
                op.body and op.body.required
            )
            default = "" if required else " = {}"
            arguments.append(Argument(text=f"input: Sse.{input_name(op)}{default}"))
        options = {Code(text="...options"): None, "signal": Code(text=SIGNAL)}
        stream = "return Resource.context(this).sse." + ".".join(path)
        result.operations.append(
            SdkOperation(
                path=path,
                source="sse:" + op.operation_id,
                arguments=(*arguments, Argument(text="options?: Sse.RequestOptions")),
                returns="",
                body=(
                    call(stream, [*("input" for _ in arguments), options], BODY_INDENT),
                ),
                imports=frozenset({"sse"}),
                doc=operation_doc(
                    op.summary,
                    op.description,
                    f"SSE {op.method.upper()} {op.path}",
                    deprecated=op.deprecated,
                ),
            )
        )


def include_runtime(result: Transports, kind: str, files: dict[str, str]) -> None:
    result.flags.add(kind)
    for path, content in files.items():
        result.files[f"src/runtime/{kind}/{path}"] = content
