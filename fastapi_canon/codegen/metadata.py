from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Self

from fastapi_canon._version import __version__


@dataclass(frozen=True, slots=True, kw_only=True)
class GenerationMetadata:
    generator: str
    generator_version: str
    schema_sha256: str
    schema_hash_encoding: str
    target: str
    python_http_client: str | None

    @classmethod
    def of(cls, document: Mapping[str, Any], *, target: str, http_client: str) -> Self:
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
