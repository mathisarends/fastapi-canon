from pathlib import Path
from typing import Any

from fastapi_canon.codegen import TargetConfig
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.streams import SdkStreams

from .contracts import render_transports
from .namespace import namespace
from .namespaces import namespaces
from .package import index_module, package_files
from .runtime import runtime_files
from .schema import SchemaTypes


def typescript_files(
    target: TargetConfig,
    documents: dict[str, Any],
    *,
    contract: Path,
    streams: SdkStreams,
    models: SdkModels,
    names: SdkOperations,
) -> dict[str, str]:
    models.validate_typescript_client(target.client_name)
    types = SchemaTypes(documents["openapi"], models)
    transports = render_transports(
        documents,
        types,
        streams=streams,
        bindings=target.bindings,
        contract=contract,
    )
    if "http" in target.sdk_transports:
        transports.flags.add("http")
    tree = namespace(transports.operations, names)
    problems = {
        name + "Problem": names.problems[source]
        for name, source in sorted(names.problem_names.items())
    }
    definitions = types.definitions()
    return {
        **transports.files,
        **package_files(target.package_name, bindings=bool(target.bindings)),
        **namespaces(tree, client_name=target.client_name),
        **runtime_files(transports.flags, models, documents, problems=problems),
        "src/models.ts": definitions,
        "src/index.ts": index_module(
            documents,
            transports,
            models=models,
            brands=set(types.brands),
            client_name=target.client_name,
            problems=tuple(problems),
        ),
    }
