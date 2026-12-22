from importlib.resources import files as resource_files
from typing import Any

from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.problems import problem_runtime
from fastapi_canon.codegen.templating import template_environment

from .contracts import render_transports
from .features import features
from .namespace import namespace
from .operations import http_operations
from .package import index_module, package_files
from .schema import SchemaTypes


def typescript_files(
    package: object,
    documents: dict[str, Any],
    *,
    models: SdkModels,
    names: SdkOperations,
) -> dict[str, str]:
    types = SchemaTypes(documents["openapi"], models)
    transports = render_transports(documents, types)
    operations = [*http_operations(types), *transports.operations]
    tree = namespace(operations, names)
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    files = {
        **transports.files,
        **package_files(package),
        **features(tree),
        "src/context.ts": env.get_template("app-context.ts.j2").render(
            flags=transports.flags
        ),
        "src/runtime/auth.ts": env.get_template("app-auth.ts.j2").render(
            flags=transports.flags
        ),
        "src/runtime/http-errors.ts": resource_files("fastapi_canon.sse.codegen")
        .joinpath("templates/errors.ts")
        .read_text(encoding="utf-8"),
        "src/runtime/http.ts": env.get_template("app-http.ts").render(),
        "src/runtime/problem.ts": problem_runtime("typescript"),
        "src/models.ts": types.definitions(),
        "src/index.ts": index_module(documents, transports),
    }
    if "webrtc" in transports.flags:
        files["src/runtime/webrtc.ts"] = env.get_template("app-webrtc.ts").render()
    if "notifications" in transports.flags:
        files["src/runtime/observe.ts"] = env.get_template("app-observe.ts").render()
    return files
