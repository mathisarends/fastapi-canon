from pathlib import Path
from typing import Any

from fastapi_canon.codegen import TargetConfig, UnsupportedContractError, schema_name
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import PythonModels, problem_uri
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.templating import template_environment
from fastapi_canon.sse.codegen import Contract

from .http import ProblemType, PythonHttp, problem_types, python_string
from .namespaces import namespace_modules, package_exports
from .webrtc import error_name, webrtc_methods
from .websockets import render_transports


def python_files(
    target: TargetConfig,
    documents: dict[str, Any],
    *,
    contract: Path,
    streams: Contract,
    catalog: SdkModels,
    names: SdkOperations,
) -> dict[str, str]:
    document = catalog.transport_document(documents["openapi"])
    models = PythonModels(
        streams.declarations,
        native_formats=True,
        keep_unknown_fields=target.unknown_fields == "keep",
    )
    http = PythonHttp(document, models)
    sessions = documents.get("webrtc", {}).get("sessions", [])
    peers, webrtc_errors = webrtc_methods(sessions, models, names)
    transports = render_transports(
        target,
        documents,
        contract=contract,
        streams=streams,
        models=models,
        catalog=catalog,
    )

    if "openapi" in target.sdk_contracts:
        transports.flags.add("http")
    if peers:
        transports.flags.add("webrtc")

    modules = namespace_modules(
        [*http.methods, *transports.methods, *peers],
        names,
        client=target.client_name,
    )
    files = transports.files
    files.update(modules.files)

    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    env.filters["python_string"] = python_string
    problems = problem_types(http, streams)
    files["client.py"] = env.get_template("app-client.py.j2").render(
        target=target,
        namespaces=modules.classes,
        root=modules.root,
        flags=transports.flags,
    )
    files["auth.py"] = env.get_template("app-auth.py.j2").render(webrtc=bool(peers))
    if peers:
        files["webrtc.py"] = env.get_template("app-webrtc.py.j2").render(
            sessions=sessions, errors=webrtc_errors, error_name=error_name
        )
    if "http" in transports.flags:
        files["http.py"] = env.get_template("app-http.py.j2").render(
            http_client=target.http_client,
            sse="sse" in transports.flags,
        )
        files["http_errors.py"] = env.get_template("app-http-errors.py.j2").render(
            problems=problems
        )
    if "http" in transports.flags or peers:
        files["formats.py"] = env.get_template("app-formats.py.j2").render()
    if http.forms:
        files["forms.py"] = env.get_template("app-forms.py.j2").render(forms=http.forms)
    files["namespaces/__init__.py"] = ""
    files["py.typed"] = ""
    error_names = [problem.name for problem in problems]
    files["__init__.py"] = package_exports(
        target.client_name,
        models=models.declarations,
        forms=http.forms,
        flags=transports.flags,
        websocket_exports=transports.websocket_exports,
        websocket_problems=transports.websocket_errors,
        webrtc_errors=webrtc_errors,
        errors=error_names,
        operation_errors=_operation_errors(names, catalog, problems),
    )
    package = target.package.replace(".", "/")
    return {f"{package}/{name}": text for name, text in files.items()}


def _operation_errors(
    names: SdkOperations, catalog: SdkModels, problems: list[ProblemType]
) -> dict[str, str]:
    http = {problem.uri: problem.name for problem in problems}
    result = {}
    for name, source in sorted(names.problem_names.items()):
        errors = set()
        for raw in names.problems[source]:
            if source.startswith("webrtc:"):
                errors.add(raw)
                continue
            schema = catalog.schemas[raw]
            if source.startswith("websocket:"):
                code = schema["properties"]["code"]["const"]
                errors.add("WebSocket" + schema_name(code) + "Error")
            elif (uri := problem_uri(schema)) and uri in http:
                errors.add(http[uri])
            else:
                raise UnsupportedContractError(f"No exception for {raw} on {source}")
        export = name + "Errors"
        result[export] = _error_tuple(export, sorted(errors))
    return result


def _error_tuple(name: str, members: list[str]) -> str:
    values = ", ".join(members) + ("," if len(members) == 1 else "")
    line = f"{name} = ({values})"
    if len(line) > 88:
        line = f"{name} = (\n" + "".join(f"    {v},\n" for v in members) + ")"
    return line + "\n"
