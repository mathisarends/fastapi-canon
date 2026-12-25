from typing import Any

from fastapi_canon.codegen.identifiers import (
    typescript_fields,
)
from fastapi_canon.codegen.identifiers import (
    typescript_identifier as identifier,
)

from .layout import BODY_INDENT, Code, call
from .operations import (
    Argument,
    SdkOperation,
    input_argument,
    input_expression,
    operation_doc,
    path_expression,
)
from .schema import SchemaTypes
from .transports import Transports

_SENDING = frozenset({"sendonly", "sendrecv"})


def webrtc_transport(
    result: Transports, document: dict[str, Any], types: SchemaTypes
) -> None:
    for session in document.get("sessions", []):
        if _SENDING.isdisjoint((session["audio"], session["video"])):
            continue
        result.flags.add("webrtc")
        result.operations.append(_viewer(session, types))


def _viewer(session: dict[str, Any], types: SchemaTypes) -> SdkOperation:
    name, path = session["name"], session["path"]
    fields = typescript_fields([*session["parameters"], *session["query"]], owner=name)
    inputs = [
        f"{fields[key]}: {types.expression(schema, use='input')}"
        for key, schema in session["parameters"].items()
    ]
    required = bool(inputs)
    query = session["query"]
    for key, field in query.items():
        required |= field["required"]
        marker = "" if field["required"] else "?"
        annotation = types.expression(field["schema"], use="input")
        inputs.append(f"{fields[key]}{marker}: {annotation}")
    arguments = (input_argument(inputs, required=required),) if inputs else ()
    target: dict[str, Any] = {
        "path": Code(text=path_expression(path)),
        "timeoutMs": session["connectionTimeoutMs"],
    }
    if query:
        target["query"] = {key: Code(text=input_expression(key)) for key in query}
    return SdkOperation(
        path=tuple(identifier(part) for part in name.split(".")),
        source=f"webrtc:{name}",
        arguments=(*arguments, Argument(text="options?: ViewerOptions")),
        returns="Promise<ViewerSession>",
        body=(call("return Resource.view", ["this", "options", target], BODY_INDENT),),
        imports=frozenset({"webrtc", "path"} if session["parameters"] else {"webrtc"}),
        doc=operation_doc(f"Receive media from {path}. This viewer never sends media."),
    )
