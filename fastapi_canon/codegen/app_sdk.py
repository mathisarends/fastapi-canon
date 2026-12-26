import json
from collections.abc import Mapping
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any

from fastapi_canon.errors import ConfigurationError

from .metadata import GenerationMetadata
from .models import SdkModels, require_discriminator_tags
from .operation_problems import operation_problems
from .operations import SdkOperations
from .python import python_files
from .registry import Rendering, TargetConfig
from .streams import sdk_streams
from .typescript import typescript_files
from .writer import json_file, write_generated_files

_MANIFEST = ".canon-app-sdk.json"


class AppSdkGenerator:
    contract = "openapi"
    optional_contracts = ("openrpc", "webrtc")
    _common = frozenset(
        {
            "transports",
            "strict",
            "diagnostics",
            "allow-diagnostics",
            "bindings",
            "client-name",
            "include-bundles",
            "include-tags",
            "include-operations",
            "operation-names",
            "model-names",
        }
    )
    settings: Mapping[str, frozenset[str]] = {
        "typescript": _common | {"package-name"},
        "python": _common | {"package", "python-http-client", "unknown-fields"},
    }

    def render(
        self, target: TargetConfig, document: dict[str, Any], contracts: Path
    ) -> Rendering:
        return self.render_application(target, {"openapi": document}, contracts)

    def render_application(
        self, target: TargetConfig, documents: dict[str, Any], contracts: Path
    ) -> Rendering:
        if target.language != "python" and target.unknown_fields != "ignore":
            raise ConfigurationError(
                f"Target {target.name} does not accept unknown_fields for "
                f"{target.language} app-sdk clients"
            )
        names = SdkOperations(target.operation_names)
        documents = require_discriminator_tags(
            names.select(documents, target, contracts)
        )
        generation = GenerationMetadata.of(
            documents,
            target=target.language,
            http_client=target.http_client,
        )
        models = SdkModels(documents, target.model_names)
        names.problems = operation_problems(documents, models)
        streams = sdk_streams(
            target, models.transport_document(documents["openapi"]), generation
        )
        if target.language == "python":
            files = python_files(
                target,
                documents,
                contract=contracts / "openrpc.json",
                streams=streams.contract,
                catalog=models,
                names=names,
            )
        else:
            files = typescript_files(
                target,
                documents,
                contract=contracts / "openrpc.json",
                streams=streams,
                models=models,
                names=names,
            )
        names.validate()
        manifest = _MANIFEST
        if target.language == "python":
            manifest = f"{target.package.replace('.', '/')}/{_MANIFEST}"
        files[manifest] = json_file(
            {
                "files": sorted([*files, manifest]),
                "generation": asdict(generation),
                "operations": names.entries,
            }
        )
        assert target.output is not None
        return Rendering(
            files=files, write=partial(_write, target.output, files, manifest)
        )


def _write(
    output: Path, files: Mapping[str, str], manifest: str, *, check: bool = False
) -> tuple[Path, ...]:
    return write_generated_files(
        output,
        files,
        manifest=manifest,
        legacy_manifests=_previous_manifests(output, manifest),
        package_manifests=(
            ".canon-websockets-sdk.json",
            ".rpcgen/manifest.json",
            ".fastapi-canon-sse.json",
            ".fastapi-streams.json",
        ),
        check=check,
        remove_empty_directories=True,
    )


def _previous_manifests(output: Path, manifest: str) -> tuple[str, ...]:
    package = manifest.removesuffix(_MANIFEST)
    try:
        previous = json.loads((output / _MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    names = previous.get("files") if isinstance(previous, dict) else None
    if (
        not package
        or not isinstance(names, list)
        or f"{package}__init__.py" not in names
    ):
        return ()
    foreign = [
        name
        for name in names
        if name != _MANIFEST and not str(name).startswith(package)
    ]
    return () if foreign else (_MANIFEST,)


GENERATOR = AppSdkGenerator()
