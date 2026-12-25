from collections.abc import Mapping
from pathlib import Path
from typing import Any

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


def write_python_runtime(
    document: dict[str, Any],
    output_dir: Path,
    options: PythonClientOptions,
) -> None:
    write_modules(output_dir, render_python_runtime(document, options))


def write_typescript_runtime(
    document: dict[str, Any],
    output_dir: Path,
    options: TypeScriptClientOptions,
) -> None:
    write_modules(output_dir, render_typescript_runtime(document, options))
