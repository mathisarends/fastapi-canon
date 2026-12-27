from typing import Any

from fastapi_canon.codegen.identifiers import (
    typescript_fields,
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

_KINDS = ("video", "audio")
_SENDING = frozenset({"sendonly", "sendrecv"})


def webrtc_transport(
    result: Transports, document: dict[str, Any], types: SchemaTypes
) -> None:
    for session in document.get("sessions", []):
        if session["audio"] == session["video"] == "inactive":
            continue
        result.flags.add("webrtc")
        result.operations.append(_operation(session, types))


def _operation(session: dict[str, Any], types: SchemaTypes) -> SdkOperation:
    name, path = session["name"], session["path"]
    referenced = types.references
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
    renegotiation = session.get("renegotiation") is True
    target: dict[str, Any] = {
        "path": Code(text=path_expression(path)),
        "timeoutMs": session["connectionTimeoutMs"],
        "offerer": session["offerer"],
        "renegotiation": renegotiation,
        "audio": session["audio"],
        "video": session["video"],
    }
    if query:
        target["query"] = {key: Code(text=input_expression(key)) for key in query}
    if protocol := session.get("subprotocol"):
        target["subprotocol"] = protocol
    if errors := session.get("errors"):
        target["errors"] = [
            {key: error[key] for key in ("code", "closeCode", "status")}
            for error in errors
        ]
    imports = {"webrtc"}
    if session["parameters"]:
        imports.add("path")
    if types.references != referenced:
        imports.add("models")
    receive = any(session[kind] in _SENDING for kind in _KINDS)
    method = "view" if receive else "publish"
    result = "ViewerSession" if receive else "WebRtcSession"
    offerer = '"browser"' if session["offerer"] == "browser" else '"peer"'
    enabled = "true" if renegotiation else "false"
    invoke = call(f"return Resource.{method}", ["this", "options", target], BODY_INDENT)
    return SdkOperation(
        path=tuple(identifier(part) for part in name.split(".")),
        source=f"webrtc:{name}",
        arguments=(*arguments, _options(session)),
        returns=f"Promise<WebRtc.{result}<{offerer}, {enabled}>>",
        body=(invoke,),
        imports=frozenset(imports),
        doc=operation_doc(f"Open the WebRTC session at {path}."),
    )


def _options(session: dict[str, Any]) -> Argument:
    allowed = []
    required = []
    for kind in _KINDS:
        if session[kind] in ("recvonly", "sendrecv"):
            allowed.append(f'"{kind}"')
        if session[kind] == "recvonly":
            required.append(f'"{kind}"')
    if not allowed:
        return Argument(text="options?: WebRtc.ViewerOptions")
    kinds = " | ".join(allowed)
    if required:
        minimum = " | ".join(required)
        return Argument(text=f"options: WebRtc.MediaOptions<{kinds}, {minimum}>")
    return Argument(text=f"options?: WebRtc.MediaOptions<{kinds}>")
