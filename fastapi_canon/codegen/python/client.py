from pathlib import Path
from typing import Any

from fastapi_canon.codegen.generators import TargetConfig
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import PythonModels
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.problems import problem_runtime
from fastapi_canon.codegen.templating import template_environment
from fastapi_canon.sse.codegen import Contract

from .http import PythonHttp, python_string
from .namespaces import namespace_modules, package_exports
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
    models = PythonModels(streams.declarations, native_formats=True)
    http = PythonHttp(document, models)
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

    modules = namespace_modules(
        [*http.methods, *transports.methods],
        names,
        client=target.client_name,
    )
    files = transports.files
    files.update(modules.files)

    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    env.filters["python_string"] = python_string
    problems = [
        (uri, model, model.removesuffix("Problem") + "Error")
        for uri, model in sorted(http.problems.items())
    ]
    files["client.py"] = env.get_template("app-client.py.j2").render(
        target=target,
        namespaces=modules.classes,
        root=modules.root,
        flags=transports.flags,
    )
    files["auth.py"] = env.get_template("app-auth.py.j2").render()
    if "http" in transports.flags:
        files["http.py"] = env.get_template("app-http.py.j2").render(
            http_client=target.http_client,
            sse="sse" in transports.flags,
            problems=problems,
        )
    if "http" in transports.flags:
        files["formats.py"] = env.get_template("app-formats.py.j2").render()
    files["problem.py"] = problem_runtime("python")
    files["namespaces/__init__.py"] = ""
    files["py.typed"] = ""
    error_names = [name for _, _, name in problems]
    files["__init__.py"] = package_exports(
        target.client_name,
        models=models.declarations,
        flags=transports.flags,
        websocket_exports=transports.websocket_exports,
        websocket_problems=transports.websocket_errors,
        errors=error_names,
    )
    package = target.package.replace(".", "/")
    return {f"{package}/{name}": text for name, text in files.items()}
