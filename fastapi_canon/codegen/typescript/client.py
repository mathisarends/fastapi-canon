from pathlib import Path
from typing import Any

from fastapi_canon.codegen.generators import TargetConfig
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.operations import SdkOperations

from .contracts import render_transports
from .features import features
from .namespace import namespace
from .operations import http_operations
from .package import index_module, package_files
from .runtime import runtime_files
from .schema import SchemaTypes


def typescript_files(
    target: TargetConfig,
    documents: dict[str, Any],
    *,
    contract: Path,
    models: SdkModels,
    names: SdkOperations,
) -> dict[str, str]:
    types = SchemaTypes(documents["openapi"], models)
    transports = render_transports(
        documents,
        types,
        bindings=target.options.get("bindings", []),
        contract=contract,
    )
    operations = [*http_operations(types), *transports.operations]
    return {
        **transports.files,
        **package_files(target.options.get("package-name", "app-client")),
        **features(namespace(operations, names)),
        **runtime_files(transports.flags),
        "src/models.ts": types.definitions(),
        "src/index.ts": index_module(documents, transports),
    }
