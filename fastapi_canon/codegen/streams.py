from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from fastapi_canon.sse.codegen import (
    Contract,
    GenerationDiagnostic,
    build_ir,
    review_diagnostics,
)

from .generators import TargetConfig
from .http_contract import streams_events
from .metadata import GenerationMetadata
from .openapi import STRING_FORMATS


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkStreams:
    contract: Contract
    component_names: Mapping[str, str]


def sdk_streams(
    target: TargetConfig,
    document: dict[str, Any],
    generation: GenerationMetadata,
) -> SdkStreams:
    diagnostics: list[GenerationDiagnostic] = []
    names: dict[str, str] = {}
    contract = Contract((), (), ())
    if streams_events(document):
        contract = build_ir(
            document,
            target="python" if target.language == "python" else "typescript",
            diagnostics=diagnostics,
            component_names=names,
        )
        if target.language == "python":
            diagnostics = [
                item
                for item in diagnostics
                if item.keyword != "format" or item.value not in STRING_FORMATS
            ]
    review_diagnostics(target, diagnostics, generation)
    return SdkStreams(contract=contract, component_names=MappingProxyType(names))
