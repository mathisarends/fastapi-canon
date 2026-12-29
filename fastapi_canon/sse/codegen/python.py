from __future__ import annotations

import re
from dataclasses import replace
from functools import partial
from importlib.resources import files
from itertools import chain

from fastapi_canon.codegen import (
    HttpClient,
    python_identifier,
    python_import,
    python_problem_runtime,
    schema_name,
)
from fastapi_canon.codegen.openapi import (
    PYTHON_HEADER,
    STRING_FORMATS,
    ContractError,
    EnumAlias,
    PythonModels,
    Reference,
    Scalar,
    StringEnum,
    Type,
    Union,
)

from .documentation import operation_doc
from .ir import Contract, Operation, Parameter
from .templating import add_filters, environment


def generate_python(  # noqa: C901, PLR0912, PLR0915 -- renders one file from top to bottom
    contract: Contract,
    *,
    http_client: HttpClient = "httpx",
    models: PythonModels | None = None,
) -> dict[str, str]:
    if http_client not in {"httpx", "httpx2"}:
        raise ContractError(f"Unsupported Python HTTP client: {http_client!r}")
    http_import = (
        "import httpx2 as httpx" if http_client == "httpx2" else "import httpx"
    )
    if models is None:
        models = PythonModels(contract.declarations)
    by_namespace: dict[tuple[str, ...], list[Operation]] = {}
    for operation in contract.operations:
        name = schema_name(operation.operation_id)
        seen = {"self", "options", "_query", "_headers", "_content", "_adapter"}
        parameters: list[Parameter] = []
        for parameter in operation.parameters:
            argument = python_identifier(parameter.name)
            if argument in seen or (operation.body and argument == "body"):
                raise ContractError(
                    f"Reserved or duplicate Python argument: {argument}"
                )
            seen.add(argument)
            type_ = parameter.type
            if not isinstance(type_, Scalar | Reference) or (
                isinstance(type_, Scalar) and type_.constraints
            ):
                type_ = models.add(name + schema_name(parameter.name), type_)
            parameters.append(replace(parameter, type=type_))
        body = operation.body
        if body:
            body = replace(body, type=models.add(name + "Body", body.type))
        event = models.add(name + "Event", operation.event)
        if operation.errors:
            for suffix in ("Error", "ErrorBody"):
                if name + suffix in models.declarations:
                    raise ContractError(
                        f"Python public error name collision: {name + suffix}"
                    )
            models.declarations[name + "Error"] = Union(
                members=tuple(error.type for error in operation.errors)
            )
            models.declarations[name + "ErrorBody"] = Reference(name=name + "Error")
        operation = replace(
            operation,
            parameters=tuple(parameters),
            body=body,
            event=event,
            http_problems=tuple(
                (uri, models.add(name + "HttpProblem", payload))
                for uri, payload in operation.http_problems
            ),
        )
        keys = tuple(python_identifier(part) for part in operation.namespace)
        for depth in range(1, len(keys) + 1):
            by_namespace.setdefault(keys[:depth], [])
        by_namespace.setdefault(keys, []).append(operation)
    env = environment()

    def render_type(value: Type) -> str:
        return models.render_type(value, hint="Anonymous", prefix="Models.")

    add_filters(
        env,
        snake=python_identifier,
        repr=repr,
        py_type=render_type,
        py_path=_path,
        operation_doc=partial(operation_doc, language="python"),
    )
    namespaces: list[dict[str, str]] = []
    output: dict[str, str] = {}
    classes = {
        keys: "".join(schema_name(key) for key in keys) + "Api" for keys in by_namespace
    }
    if len(set(classes.values())) != len(classes):
        raise ContractError("Python client namespace class name collision")
    for keys, operations in sorted(by_namespace.items()):
        name = ".".join(keys)
        if keys and keys[0] == "aclose":
            raise ContractError("Reserved Python client namespace: aclose")
        if "api" in keys[1:]:
            raise ContractError(f"Reserved Python client namespace: {name}")
        members = [python_identifier(operation.name) for operation in operations]
        if not keys and "aclose" in members:
            raise ContractError("Reserved Python client operation: aclose")
        children = [
            {"name": child[-1], "class_name": classes[child]}
            for child in sorted(by_namespace)
            if len(child) > 1 and child[:-1] == keys
        ]
        if len({*members, *(child["name"] for child in children)}) != len(
            members
        ) + len(children):
            raise ContractError(f"Python operation name collision in {name}")
        class_name = classes[keys]
        directory = "/".join(("namespaces", *keys)) if keys else "_root"
        if len(keys) == 1:
            namespaces.append(
                {
                    "name": keys[0],
                    "directory": ".".join(("namespaces", *keys)),
                    "class_name": class_name,
                }
            )
        functions = ["Transport"]
        if any(op.envelope for op in operations):
            functions.append("Event")
        if operations:
            functions.append("RequestOptions")
        params = list(chain.from_iterable(op.parameters for op in operations))
        validator = "validate_parameter"
        if any(python_identifier(param.name) == validator for param in params):
            validator = "_validate_parameter"
        if params:
            imported = (
                "validate_parameter as _validate_parameter"
                if validator == "_validate_parameter"
                else validator
            )
            functions.append(imported)
        for location, function in (
            ("path", "encode_path"),
            ("query", "append_query"),
            ("header", "set_header"),
        ):
            if any(param.location == location for param in params):
                functions.append(function)
        models_package = "." * (len(keys) + 2)
        formats_package = models_package + "."
        runtime_import = python_import(f"{models_package}runtime", sorted(functions))
        output[f"{directory}/api.py"] = env.get_template("python/api.py.j2").render(
            class_name=class_name,
            operations=sorted(operations, key=lambda op: op.name),
            native_formats=models.native_formats
            and any(
                isinstance(param.type, Scalar) and param.type.format in STRING_FORMATS
                for param in params
            ),
            runtime_import=runtime_import,
            validator=validator,
            children=children,
            formats_package=formats_package,
            models_package=models_package,
        )
        output[f"{directory}/__init__.py"] = (
            PYTHON_HEADER + f"from .api import {class_name} as {class_name}\n"
        )
    if namespaces:
        output["namespaces/__init__.py"] = PYTHON_HEADER
    output["models.py"] = models.render()
    output["client.py"] = env.get_template("python/client.py.j2").render(
        namespaces=namespaces,
        root=classes.get(()),
        http_import=http_import,
    )
    output["problem.py"] = python_problem_runtime()
    output["runtime.py"] = runtime_source(http_client=http_client)
    output["__init__.py"] = PYTHON_HEADER + (
        "from .client import Client as Client\n"
        "from .problem import (\n"
        "    ApiError as ApiError, Problem as Problem, HttpError as HttpError,\n"
        "    ValidationIssue as ValidationIssue,\n"
        "    ProblemError as ProblemError, ProtocolError as ProtocolError,\n"
        "    TransportError as TransportError,\n"
        ")\n"
        "from .runtime import (\n"
        "    RequestOptions as RequestOptions,\n"
        "    EventStreamError as EventStreamError,\n"
        "    EventStreamParseError as EventStreamParseError,\n"
        ")\n"
    )
    envelopes = any(op.envelope for op in contract.operations)
    if envelopes:
        output["__init__.py"] += "from .runtime import Event as Event\n"
    for name, type_ in sorted(models.declarations.items()):
        if isinstance(type_, StringEnum | EnumAlias):
            if name in {
                *({"Event"} if envelopes else ()),
                "Client",
                "ApiError",
                "RequestOptions",
                "TransportError",
                "HttpError",
                "ValidationIssue",
                "EventStreamError",
                "EventStreamParseError",
            }:
                raise ContractError(f"Reserved Python enum name: {name}")
            output["__init__.py"] += f"from .models import {name} as {name}\n"
    output["py.typed"] = ""
    return output


def runtime_source(*, http_client: HttpClient = "httpx") -> str:
    http_import = (
        "import httpx2 as httpx" if http_client == "httpx2" else "import httpx"
    )
    return (
        files(__package__)
        .joinpath("templates/python/runtime.py")
        .read_text(encoding="utf-8")
        .replace("\nimport httpx\n", f"\n{http_import}\n", 1)
        .replace(
            "from fastapi_canon.codegen.templates.problem import",
            "from .problem import",
        )
    )


def _path(operation: Operation) -> str:
    parts: list[str] = []
    cursor = 0
    for match in re.finditer(r"\{([^{}]+)\}", operation.path):
        parts.append(repr(operation.path[cursor : match.start()]))
        parts.append(f"encode_path({python_identifier(match[1])})")
        cursor = match.end()
    parts.append(repr(operation.path[cursor:]))
    return " + ".join(parts)
