from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fastapi_canon._version import __version__
from fastapi_canon.codegen import write_generated_files
from fastapi_canon.errors import ConfigurationError

MANIFEST = ".fastapi-canon-sse.json"
_LEGACY_MANIFEST = ".fastapi-streams.json"


@dataclass(frozen=True, slots=True, kw_only=True)
class GenerationMetadata:
    generator: str
    generator_version: str
    schema_sha256: str
    schema_hash_encoding: str
    target: str
    python_http_client: str | None

    @classmethod
    def of(
        cls, document: Mapping[str, Any], *, target: str, http_client: str
    ) -> GenerationMetadata:
        encoded = json.dumps(
            document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return cls(
            generator="fastapi-canon",
            generator_version=__version__,
            schema_sha256=hashlib.sha256(encoded).hexdigest(),
            schema_hash_encoding="canonical-json-v1",
            target=target,
            python_http_client=http_client if target == "python" else None,
        )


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
