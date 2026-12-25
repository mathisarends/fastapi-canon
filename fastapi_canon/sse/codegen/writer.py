from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi_canon.codegen import GenerationMetadata, write_generated_files
from fastapi_canon.errors import ConfigurationError

MANIFEST = ".fastapi-canon-sse.json"
_LEGACY_MANIFEST = ".fastapi-streams.json"


def write_files(
    output: Path,
    files: Mapping[str, str],
    *,
    check: bool = False,
    generation: GenerationMetadata | None = None,
) -> tuple[Path, ...]:
    expected = planned_files(files, generation=generation)
    return write_generated_files(
        output,
        expected,
        manifest=MANIFEST,
        legacy_manifests=(_LEGACY_MANIFEST,),
        check=check,
    )


def planned_files(
    files: Mapping[str, str],
    *,
    generation: GenerationMetadata | None = None,
) -> dict[str, str]:
    expected = dict(files)
    for name in (MANIFEST, _LEGACY_MANIFEST):
        if name in expected:
            raise ConfigurationError(f"{name} is reserved")
    metadata: dict[str, Any] = {"files": sorted(files)}
    if generation is not None:
        metadata["generation"] = asdict(generation)
    expected[MANIFEST] = json.dumps(metadata, indent=2, sort_keys=True) + "\n"
    return expected
