import json
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

from .generators import Rendering, TargetConfig
from .models import SdkModels, require_discriminator_tags
from .operations import SdkOperations
from .writer import json_file, write_generated_files

_MANIFEST = ".canon-app-sdk.json"


class AppSdkGenerator:
    contract = "openapi"
    optional_contracts = ("openrpc", "webrtc")
    settings: Mapping[str, frozenset[str]] = {
        "typescript": frozenset(
            {
                "package-name",
                "bindings",
                "include-bundles",
                "include-tags",
                "include-operations",
                "operation-names",
                "model-names",
            }
        ),
        "python": frozenset(
            {
                "package",
                "client-name",
                "python-http-client",
                "include-bundles",
                "include-tags",
                "include-operations",
                "operation-names",
                "model-names",
            }
        ),
    }

    def render(
        self, target: TargetConfig, document: dict[str, Any], contracts: Path
    ) -> Rendering:
        return self.render_application(target, {"openapi": document}, contracts)

    def render_application(
        self, target: TargetConfig, documents: dict[str, Any], contracts: Path
    ) -> Rendering:
        names = SdkOperations(target.options.get("operation-names", {}))
        selected = names.select(
            documents["openapi"],
            tags=target.options.get("include-tags"),
            operations=target.include_operations,
        )
        documents = require_discriminator_tags({**documents, "openapi": selected})
        models = SdkModels(documents, target.options.get("model-names", {}))
        if target.language == "python":
            from .python import python_files

            files = python_files(target, documents, catalog=models, names=names)
        else:
            from .typescript import typescript_files

            files = typescript_files(
                target,
                documents,
                contract=contracts / "openrpc.json",
                models=models,
                names=names,
            )
        names.validate()
        manifest = _MANIFEST
        if target.language == "python":
            manifest = f"{target.package.replace('.', '/')}/{_MANIFEST}"
        files[manifest] = json_file(
            {"files": sorted([*files, manifest]), "operations": names.entries}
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
        check=check,
        protect_unowned=True,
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
