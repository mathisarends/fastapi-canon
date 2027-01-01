from pathlib import Path
from typing import Any

from fastapi_canon.codegen import TargetConfig
from fastapi_canon.codegen.features import Features, SdkInputs

from .contracts import render_transports
from .features import feature_files
from .fields import FieldTable
from .namespace import namespace
from .namespaces import namespaces
from .package import index_module, package_files
from .query import query_files
from .runtime import runtime_files
from .schema import SchemaTypes


def typescript_files(
    target: TargetConfig,
    documents: dict[str, Any],
    inputs: SdkInputs,
    *,
    contract: Path,
) -> dict[str, str]:
    names = inputs.names
    models = inputs.models
    streams = inputs.streams
    models.validate_typescript_client(target.client_name)
    types = SchemaTypes(documents["openapi"], models)
    fields = FieldTable(documents)
    names.inputs = frozenset(fields.inputs)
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
    problems = tuple(name + "Problem" for name in sorted(names.problem_names))
    features = Features(documents, models, names)
    for name, source in transports.stream_sources.items():
        features.use(name, features.operations[source][:-1])
    slices = feature_files(features, types, names, transports=transports, fields=fields)
    root = slices.pop("src/index.ts")
    clients = namespaces(tree, features, client_name=target.client_name)
    if target.tanstack_query:
        clients |= query_files(tree, features, client_name=target.client_name)
    return {
        **transports.files,
        **package_files(
            target.package_name,
            features,
            bindings=bool(target.bindings),
            query=target.tanstack_query,
        ),
        **clients,
        **runtime_files(transports.flags, models, fields, problems=bool(problems)),
        **slices,
        "src/index.ts": index_module(
            documents,
            transports,
            models=models,
            brands=set(types.brands),
            client_name=target.client_name,
            problems=problems,
        )
        + root,
    }
