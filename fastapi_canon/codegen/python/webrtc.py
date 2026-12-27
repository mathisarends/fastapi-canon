from collections.abc import Mapping
from typing import Any

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.identifiers import python_identifier, schema_name
from fastapi_canon.codegen.openapi import (
    STRING_FORMATS,
    OpenApiTypes,
    PythonModels,
    Scalar,
)
from fastapi_canon.codegen.operations import SdkOperations

from .http import PythonMethod, mapping, python_string


def webrtc_methods(
    sessions: list[dict[str, Any]], models: PythonModels, names: SdkOperations
) -> tuple[list[PythonMethod], list[str]]:
    methods = []
    codes: dict[str, str] = {}
    for session in sessions:
        method = _method(session, models)
        methods.append(method)
        errors = []
        for error in session.get("errors", ()):
            code = error["code"]
            name = error_name(code)
            if codes.setdefault(name, code) != code:
                raise ClientNameError(f"WebRTC error name collision at {name}")
            errors.append(name)
        if errors:
            names.problems[method.source] = tuple(errors)
    return methods, sorted(codes)


def error_name(code: str) -> str:
    return "WebRTC" + schema_name(code) + "Error"


def _method(session: dict[str, Any], models: PythonModels) -> PythonMethod:
    name = session["name"]
    parameters, query = session["parameters"], session["query"]
    inputs = [(key, schema, True) for key, schema in parameters.items()]
    inputs.extend(
        (key, field["schema"], field["required"]) for key, field in query.items()
    )
    signature = []
    types = OpenApiTypes({})
    imports = {"AbstractAsyncContextManager", "SignalingPeer"}
    model_names = set()
    reserved = {"self", "open_timeout_seconds"}
    for wire, schema, required in inputs:
        key = python_identifier(wire)
        if key in reserved:
            raise ClientNameError(f"Reserved or duplicate Python argument: {key}")
        reserved.add(key)
        hint = schema_name(name) + schema_name(wire)
        value = types.parse(schema)
        if isinstance(value, Scalar) and not value.constraints:
            annotation = (
                models.render_type(value, hint=hint)
                .removeprefix("_formats.")
                .removeprefix("_uuid.")
            )
            if annotation in (*STRING_FORMATS.values(), "JsonValue"):
                imports.add(annotation)
        else:
            annotation = models.add(hint, value).name
            model_names.add(annotation)
        default = "" if required else " | None = None"
        signature.append(f"{key}: {annotation}{default}")
    timeout = float(session["connectionTimeoutMs"]) / 1000 + 1
    signature.append(f"open_timeout_seconds: float = {timeout!r}")
    return PythonMethod(
        source=f"webrtc:{name}",
        path=tuple(python_identifier(part) for part in name.split(".")),
        webrtc=name,
        signature=tuple(signature),
        imports=frozenset(imports),
        models=frozenset(model_names),
        returns="AbstractAsyncContextManager[SignalingPeer]",
        arguments=(
            _arguments("parameters", parameters),
            _arguments("query", query),
            "open_timeout_seconds=open_timeout_seconds",
        ),
    )


def _arguments(key: str, inputs: Mapping[str, object]) -> str:
    entries = [f"{python_string(raw)}: {python_identifier(raw)}" for raw in inputs]
    return mapping(f"{key}=", entries)
