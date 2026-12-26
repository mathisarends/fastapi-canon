from __future__ import annotations

import json
from collections.abc import Mapping, Set
from typing import Any

from fastapi_canon.codegen import python_import, schema_name
from fastapi_canon.websockets.codegen.options import PythonClientOptions
from fastapi_canon.websockets.codegen.templating import render_template


class Imports:
    def __init__(
        self,
        relative_to: str | None = None,
        *,
        level: int = 1,
        models_from: str = "",
    ) -> None:
        self._modules: dict[str, set[str]] = {}
        self._plain: set[str] = set()
        self._relative_to = relative_to
        self._prefix = "." * level
        self._models_from = models_from

    def model(self, name: str) -> str:
        if not self._models_from:
            return schema_name(name)
        self.add(self._models_from, "models as _socket_models")
        return f"_socket_models.{schema_name(name)}"

    def add(self, module: str, *names: str) -> None:
        if names:
            self._modules.setdefault(self._resolve(module), set()).update(names)

    def add_module(self, module: str) -> None:
        self._plain.add(module)

    @property
    def names(self) -> Mapping[str, Set[str]]:
        return self._modules

    def render(self) -> str:
        groups: dict[int, list[str]] = {}
        for module in sorted(self._plain):
            groups.setdefault(_import_group(module), []).append(f"import {module}")
        for module in sorted(self._modules):
            groups.setdefault(_import_group(module), []).append(
                python_import(
                    module,
                    sorted(
                        self._modules[module],
                        key=_import_name_key,
                    ),
                )
            )
        return "\n\n".join("\n".join(groups[rank]) for rank in sorted(groups))

    def _resolve(self, module: str) -> str:
        package = self._relative_to
        if package is None:
            return module
        if module == package:
            return self._prefix
        if module.startswith(f"{package}."):
            return self._prefix + module[len(package) + 1 :]
        return module


def runtime_module(options: PythonClientOptions) -> str:
    return f"{options.package}.internal"


def docstring(value: str) -> str:
    return " ".join(value.split()).replace('"""', '"""')


def collapse_blank_lines(body: str) -> str:
    while "\n\n\n\n" in body:
        body = body.replace("\n\n\n\n", "\n\n\n")
    return body


def render_module(
    options: PythonClientOptions,
    imports: Imports,
    body: str,
    *,
    future_annotations: bool = False,
) -> str:
    rendered_imports = imports.render()
    import_spacing = ""
    if rendered_imports:
        if not body:
            import_spacing = "\n"
        elif body.startswith(("class ", "def ", "async def ", "@")):
            import_spacing = "\n\n\n"
        else:
            import_spacing = "\n\n"
    rendered = render_template(
        "python/module.py.j2",
        source=options.source,
        future_annotations=future_annotations,
        imports=rendered_imports,
        import_spacing=import_spacing,
        body=body.rstrip(),
    )
    return f"{rendered.rstrip()}\n"


def literal(value: Any) -> str:  # noqa: PLR0911 -- one branch per schema form
    match value:
        case str():
            return json.dumps(value, ensure_ascii=False)
        case None:
            return "None"
        case True:
            return "True"
        case False:
            return "False"
        case dict():
            items = ", ".join(f"{literal(k)}: {literal(v)}" for k, v in value.items())
            return f"{{{items}}}"
        case list():
            return f"[{', '.join(literal(item) for item in value)}]"
        case _:
            return repr(value)


def tuple_literal(values: tuple[Any, ...]) -> str:
    if not values:
        return "()"
    items = ", ".join(literal(value) for value in values)
    suffix = "," if len(values) == 1 else ""
    return f"({items}{suffix})"


def _import_name_key(name: str) -> tuple[int, str]:
    if len(name) > 1 and name.isupper():
        group = 0
    elif name[0].isupper():
        group = 1
    else:
        group = 2
    return group, name.casefold()


def _import_group(module: str) -> int:
    if module.startswith("."):
        return 3
    root = module.split(".", 1)[0]
    if root in {
        "__future__",
        "abc",
        "asyncio",
        "collections",
        "contextlib",
        "dataclasses",
        "datetime",
        "enum",
        "math",
        "types",
        "typing",
        "uuid",
    }:
        return 0
    if root in {
        "pydantic",
        "pydantic_core",
        "typing_extensions",
        "fastapi_canon",
    }:
        return 1
    return 2
