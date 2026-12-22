import json
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

from fastapi_canon.codegen import Rendering, TargetConfig

_DIAGNOSTICS = frozenset(
    {"strict", "diagnostics", "allow-diagnostics", "include-operations"}
)


class SseGenerator:
    contract = "openapi"
    settings: Mapping[str, frozenset[str]] = {
        "typescript": _DIAGNOSTICS,
        "python": _DIAGNOSTICS | {"python-http-client"},
    }

    def render(
        self,
        target: TargetConfig,
        document: dict[str, Any],
        contracts: Path,  # pylint: disable=unused-argument  # ClientGenerator signature
    ) -> Rendering:
        from .diagnostics import (
            GenerationDiagnostic,
            accepted_diagnostics,
            emit_diagnostics,
            write_diagnostics,
        )
        from .ir import build_ir
        from .openapi import ContractError
        from .python import generate_python
        from .typescript import (
            generate_typescript,
        )
        from .writer import (
            GenerationMetadata,
            planned_files,
            write_files,
        )

        assert target.output is not None
        language = "python" if target.language == "python" else "typescript"
        diagnostics: list[GenerationDiagnostic] = []
        contract = build_ir(
            document,
            target=language,
            diagnostics=diagnostics,
            include_operations=target.include_operations,
        )
        generation = GenerationMetadata.of(
            document, target=language, http_client=target.http_client
        )
        if target.diagnostics is not None:
            write_diagnostics(
                target.diagnostics, diagnostics, set(), generation=generation
            )
        accepted: set[str] = (
            accepted_diagnostics(
                diagnostics,
                json.loads(target.allow_diagnostics.read_text(encoding="utf-8")),
            )
            if target.allow_diagnostics
            else set()
        )
        if target.diagnostics is not None:
            write_diagnostics(
                target.diagnostics, diagnostics, accepted, generation=generation
            )
        pending = [item for item in diagnostics if item.id not in accepted]
        emit_diagnostics(pending)
        if target.strict and pending:
            raise ContractError(
                f"{len(pending)} unaccepted SSE generation diagnostics for "
                f"{target.name}; review diagnostics and explicit allowances"
            )
        generated = (
            generate_python(contract, http_client=target.http_client)
            if language == "python"
            else generate_typescript(contract)
        )
        return Rendering(
            files=planned_files(generated, generation=generation),
            write=partial(write_files, target.output, generated, generation=generation),
        )


GENERATOR = SseGenerator()
