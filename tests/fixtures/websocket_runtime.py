from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi_canon import codegen
from fastapi_canon.websockets.codegen import (
    PythonClientOptions,
    TypeScriptClientOptions,
    build_ir,
)
from fastapi_canon.websockets.codegen.python import render_files as python_files
from fastapi_canon.websockets.codegen.typescript import render_files as typescript_files
from tests.fixtures.generation import write_modules


def render_python_runtime(
    document: dict[str, Any], options: PythonClientOptions
) -> Mapping[str, str]:
    return python_files(build_ir(document), options)


def render_typescript_runtime(
    document: dict[str, Any], options: TypeScriptClientOptions
) -> Mapping[str, str]:
    return typescript_files(build_ir(document), options)


def shared_runtime(document: dict[str, Any], language: str) -> Mapping[str, str]:
    generator = codegen.load_generator("app-sdk")
    assert isinstance(generator, codegen.ApplicationGenerator)
    target = codegen.TargetConfig(
        name="shared",
        language=language,
        transports=("websocket",),
        output=Path(),
        package="sdk",
    )
    return generator.render_application(target, {"openrpc": document}, Path()).files


def render_python_package(
    document: dict[str, Any],
    options: PythonClientOptions,
) -> dict[str, str]:
    modules = render_python_runtime(document, options)
    shared = shared_runtime(document, "python")
    return {
        "__init__.py": "",
        "auth.py": shared["sdk/auth.py"],
        "problem.py": shared["sdk/problem.py"],
        **{f"websocket/{path}": source for path, source in modules.items()},
        "websocket/internal/problem.py": shared["sdk/websocket/internal/problem.py"],
    }


def write_python_runtime(
    document: dict[str, Any],
    output_dir: Path,
    options: PythonClientOptions,
) -> None:
    write_modules(output_dir, render_python_package(document, options))


def render_typescript_package(
    document: dict[str, Any],
    options: TypeScriptClientOptions,
    *,
    folder: str = "websocket",
) -> dict[str, str]:
    modules = render_typescript_runtime(document, options)
    shared = shared_runtime(document, "typescript")
    return {
        "fields.ts": shared["src/runtime/fields.ts"],
        "problem.ts": shared["src/runtime/problem.ts"],
        "url.ts": shared["src/runtime/url.ts"],
        **{f"{folder}/{path}": source for path, source in modules.items()},
    }


def write_typescript_runtime(
    document: dict[str, Any],
    output_dir: Path,
    options: TypeScriptClientOptions,
) -> None:
    write_modules(
        output_dir.parent,
        render_typescript_package(document, options, folder=output_dir.name),
    )
