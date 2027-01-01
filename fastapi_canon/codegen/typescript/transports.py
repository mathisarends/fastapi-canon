from urllib.parse import unquote

from fastapi_canon.codegen.identifiers import (
    schema_name,
    typescript_identifier as identifier,
)
from fastapi_canon.codegen.schema_emitter import SharedModels
from fastapi_canon.codegen.streams import SdkStreams
from fastapi_canon.sse.codegen import generate_typescript, input_name

from .layout import BODY_INDENT, Code, call
from .operations import Argument, SdkOperation, operation_doc

MODELS = "../contracts.ts"
SIGNAL = "Resource.context(this).signal(options?.signal)"


class Transports:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.operations: list[SdkOperation] = []
        self.flags: set[str] = set()
        self.stream_enums: tuple[str, ...] = ()
        self.stream_sources: dict[str, str] = {}
        self.stream_types: list[str] = []
        self.websocket_errors: tuple[str, ...] = ()


def sse_transport(result: Transports, streams: SdkStreams) -> None:

    ir = streams.contract
    exports = {
        local: unquote(ref.split("/", 3)[-1]).replace("~1", "/").replace("~0", "~")
        for ref, local in streams.component_names.items()
        if len(unquote(ref).split("/")) == 4
    }
    files = generate_typescript(
        ir, shared_models=SharedModels(module=MODELS, names=exports)
    )
    include_runtime(result, "sse", files)
    result.stream_enums = ir.enum_names
    result.stream_types.append("RequestOptions")
    if any(op.envelope for op in ir.operations):
        result.stream_types.append("Event")
    for op in ir.operations:
        path = (*map(identifier, op.namespace), op.name)
        start = len(result.stream_types)
        arguments = []
        if op.errors:
            result.stream_types.append(schema_name(op.operation_id) + "ErrorBody")
        if op.parameters or op.body:
            result.stream_types.append(input_name(op))
            required = any(p.required for p in op.parameters) or (
                op.body and op.body.required
            )
            default = "" if required else " = {}"
            arguments.append(Argument(text=f"input: Sse.{input_name(op)}{default}"))
        for name in result.stream_types[start:]:
            result.stream_sources[name] = "sse:" + op.operation_id
        options = {Code(text="...options"): None, "signal": Code(text=SIGNAL)}
        request_options = "options?: Sse.RequestOptions"
        if op.resumable:
            request_options += " & { resume?: boolean | string }"
        stream = "return Resource.context(this).sse." + ".".join(path)
        result.operations.append(
            SdkOperation(
                path=path,
                source="sse:" + op.operation_id,
                arguments=(*arguments, Argument(text=request_options)),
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
        result.files[f"src/transport/{kind}/{path}"] = content
