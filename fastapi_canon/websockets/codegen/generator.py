from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

from fastapi_canon.codegen import Rendering, TargetConfig


class WebSocketGenerator:
    contract = "openrpc"
    settings: Mapping[str, frozenset[str]] = {
        "typescript": frozenset({"client-name", "bindings"}),
        "python": frozenset({"client-name", "package", "bindings"}),
    }

    def render(
        self, target: TargetConfig, document: dict[str, Any], contracts: Path
    ) -> Rendering:
        from . import (
            PythonClientOptions,
            TypeScriptClientOptions,
            render_python_client,
            render_typescript_client,
            write_files,
        )
        from .bindings import load_binding

        assert target.output is not None
        source = contracts / "openrpc.json"
        bindings = tuple(map(load_binding, target.bindings))
        generated = (
            dict(
                render_python_client(
                    document,
                    PythonClientOptions(
                        package=target.package,
                        client_name=target.client_name,
                        source=source.name,
                        contract=source,
                        bindings=bindings,
                    ),
                )
            )
            if target.language == "python"
            else dict(
                render_typescript_client(
                    document,
                    TypeScriptClientOptions(
                        client_name=target.client_name,
                        source=source.name,
                        contract=source,
                        bindings=bindings,
                    ),
                )
            )
        )
        return Rendering(
            files=generated, write=partial(write_files, target.output, generated)
        )


GENERATOR = WebSocketGenerator()
