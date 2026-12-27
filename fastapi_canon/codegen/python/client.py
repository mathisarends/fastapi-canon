from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi_canon.codegen import TargetConfig, template_environment
from fastapi_canon.codegen.features import FeaturePath, Features, SdkInputs, directory
from fastapi_canon.codegen.openapi import PythonModels

from .declarations import Declarations
from .exports import Exports
from .formatting import format_sources
from .http import PythonHttp, problem_types, python_string
from .namespaces import namespace_modules, namespaces
from .webrtc import error_name, webrtc_methods
from .websockets import render_transports


def python_files(
    target: TargetConfig,
    documents: dict[str, Any],
    inputs: SdkInputs,
    *,
    contract: Path,
) -> dict[str, str]:
    names = inputs.names
    catalog = inputs.models
    streams = inputs.streams.contract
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

    methods = [*http.methods, *transports.methods, *peers]
    tree = namespaces(methods, names)
    features = Features(documents, catalog, names)
    declarations = Declarations(features)
    declarations.add(transports.files.pop("models.py", ""))
    declarations.add(transports.files.pop("websocket/models.py", ""))
    declarations.plan(methods)
    modules = namespace_modules(tree, declarations, client=target.client_name)
    exports = Exports(declarations, names)
    files = declarations.render()
    files.update(modules.files)
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    env.filters["python_string"] = python_string
    problems = problem_types(http, streams)
    files.update(exports.errors(problems, catalog))
    files["client.py"] = env.get_template("app-client.py.j2").render(
        target=target,
        namespaces=modules.classes,
        root=modules.root,
        flags=transports.flags,
    )
    files["context.py"] = env.get_template("app-context.py.j2").render(
        target=target, flags=transports.flags
    )
    runtime = transports.files
    runtime["auth.py"] = env.get_template("app-auth.py.j2").render(webrtc=bool(peers))
    if peers:
        runtime["webrtc.py"] = env.get_template("app-webrtc.py.j2").render(
            sessions=sessions, errors=webrtc_errors, error_name=error_name
        )
    if "http" in transports.flags:
        runtime["http.py"] = env.get_template("app-http.py.j2").render(
            http_client=target.http_client,
            sse="sse" in transports.flags,
            problems=problems,
        )
        runtime["options.py"] = env.get_template("app-options.py.j2").render(
            http_client=target.http_client
        )
    if "http" in transports.flags or peers:
        runtime["formats.py"] = env.get_template("app-formats.py.j2").render()
    forms = _forms(http, features, files)
    if transports.flags & {"sse", "websocket"} or any(
        "_models" in m.imports for m in http.methods
    ):
        contracts = exports.contracts()
        if contracts:
            runtime["contracts.py"] = contracts
    for filename, source in runtime.items():
        files["transport/" + filename] = source
    files["py.typed"] = ""
    files.update(
        exports.packages(
            target.client_name, transports, forms=forms, webrtc_errors=webrtc_errors
        )
    )
    format_sources(files, package=target.package)
    package = target.package.replace(".", "/")
    return {f"{package}/{name}": text for name, text in files.items()}


def _forms(
    http: PythonHttp, features: Features, files: dict[str, str]
) -> dict[FeaturePath, list[str]]:
    forms: dict[FeaturePath, list[str]] = defaultdict(list)
    for method in http.methods:
        if method.form:
            forms[features.operations[method.source][:-1]].append(method.form)
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    env.filters["python_string"] = python_string
    for path, group in forms.items():
        definitions = {name: http.forms[name] for name in group}
        files[directory(path) + "forms.py"] = env.get_template(
            "app-forms.py.j2"
        ).render(
            forms=definitions,
            root="." * (len(path) + 1),
        )
    return forms
