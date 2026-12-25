from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

from fastapi_canon.codegen import GenerationMetadata, Rendering, TargetConfig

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
        from .diagnostics import GenerationDiagnostic, review_diagnostics
        from .ir import build_ir
        from .python import generate_python
        from .typescript import (
            generate_typescript,
        )
        from .writer import (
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
        review_diagnostics(target, diagnostics, generation)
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
