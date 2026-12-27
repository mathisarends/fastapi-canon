from collections.abc import Mapping
from itertools import chain

from fastapi_canon.codegen import schema_name
from fastapi_canon.websockets.codegen.bindings import SocketBinding
from fastapi_canon.websockets.codegen.ir import (
    ClientIr,
    EnumDecl,
    MessageStreamDecl,
    ModelDecl,
    RouteDecl,
)
from fastapi_canon.websockets.codegen.options import (
    PythonClientOptions,
    SocketProtocolName,
)
from fastapi_canon.websockets.codegen.templating import render_template

from .annotations import field_line
from .filters import UNTYPED_SOCKETS, template_filters
from .naming import model_field_name, model_names
from .source import Imports, collapse_blank_lines, render_module, runtime_module


def render_models(
    ir: ClientIr, options: PythonClientOptions, shared: frozenset[str]
) -> str:
    imports = Imports(relative_to=options.package)
    for name in sorted(shared):
        local = schema_name(name)
        imports.add("..models", f"{name} as {local}")
    if ir.models:
        imports.add("pydantic", "BaseModel", "ConfigDict")
    for declaration in ir.declarations:
        match declaration:
            case EnumDecl():
                imports.add("enum", "IntEnum" if declaration.integral else "StrEnum")
            case ModelDecl() if declaration.closed:
                imports.add("pydantic", "ConfigDict")
            case _:
                pass
    declarations = [d for d in ir.declarations if d.name not in shared]
    models = [m for m in ir.models if m.name not in shared]
    body = render_template(
        "python/models.py.j2",
        filters={
            **template_filters(imports, options).mapping(),
            "field_line": lambda field: field_line(field, imports),
            "model_field_name": model_field_name,
        },
        declarations=declarations,
        models=models,
        keep_unknown_fields=options.keep_unknown_fields,
    )
    body = collapse_blank_lines(body)
    return render_module(options, imports, body, future_annotations=True)


def render_routes(ir: ClientIr, options: PythonClientOptions) -> str:
    imports = Imports(relative_to=options.package)
    if ir.operations or ir.message_streams:
        imports.add("pydantic", "TypeAdapter")
    if ir.operations:
        imports.add(runtime_module(options), "WebSocketRouteInfo")
    if ir.message_streams:
        imports.add(runtime_module(options), "WebSocketStreamInfo")
    for route in ir.operations:
        params_models = (
            () if route.params_model is None else (schema_name(route.params_model),)
        )
        imports.add(
            f"{options.package}.models",
            *params_models,
            *model_names(route.result),
        )
    for event in ir.message_streams:
        if event.errors:
            imports.add(f"{options.package}.errors", "error_from_response")
        imports.add(
            f"{options.package}.models",
            *model_names(event.payload),
            *(() if event.params_model is None else (schema_name(event.params_model),)),
        )
    body = render_template(
        "python/routes.py.j2",
        filters=template_filters(imports, options).mapping(),
        routes=ir.operations,
        message_streams=ir.message_streams,
    )
    return render_module(options, imports, body)


def render_endpoints(ir: ClientIr, options: PythonClientOptions) -> str:
    imports = Imports(relative_to=options.package)
    imports.add("collections.abc", "Mapping")
    imports.add("dataclasses", "dataclass", "replace")
    imports.add("enum", "StrEnum")
    imports.add(
        runtime_module(options),
        "WebSocketConnectionInfo",
        "WebSocketTransportDescriptor",
    )
    if any(connection.variables for connection in ir.connections):
        imports.add(runtime_module(options), "WebSocketConnectionVariable")
    body = render_template(
        "python/endpoints.py.j2",
        filters=template_filters(imports, options).mapping(),
        connections=ir.connections,
    )
    body = collapse_blank_lines(body)
    return render_module(options, imports, body)


def render_streams(ir: ClientIr, options: PythonClientOptions) -> str:
    imports = Imports(relative_to=options.package)
    imports.add_module("asyncio")
    imports.add(
        "collections.abc",
        "AsyncGenerator",
        "Awaitable",
        "Callable",
        "Mapping",
    )
    imports.add("contextlib", "asynccontextmanager")
    imports.add("dataclasses", "dataclass", "field")
    imports.add("enum", "StrEnum")
    imports.add("math", "isfinite")
    imports.add("types", "MappingProxyType")
    imports.add("typing", "Any", "Literal", "Protocol", "Self")
    imports.add("pydantic", "BaseModel", "ConfigDict")
    imports.add(
        runtime_module(options),
        "WebSocketConnectionVariable",
        "BinaryStreamTimeoutError",
        "WebSocketClosedError",
        "WebSocketConnectError",
        "WebSocketOpenerError",
        "WebSocketTransportError",
        "resolve_url_template",
    )
    imports.add(
        runtime_module(options), "WebSocketFailedError", "WebSocketRefusedError"
    )
    body = render_template(
        "python/streams.py.j2",
        filters=template_filters(imports, options).mapping(),
        streams=ir.binary_streams,
    )
    body = collapse_blank_lines(body)
    return render_module(options, imports, body)


def render_sockets(ir: ClientIr, options: PythonClientOptions) -> str:
    imports = Imports(relative_to=options.package)
    imports.add(
        "collections.abc",
        "AsyncGenerator",
        "Awaitable",
        "Callable",
        "Mapping",
    )
    imports.add("contextlib", "asynccontextmanager")
    imports.add("dataclasses", "dataclass", "field")
    imports.add("enum", "StrEnum")
    imports.add("types", "MappingProxyType")
    imports.add("typing", "Literal", "Protocol", "Self")
    imports.add(
        runtime_module(options),
        "WebSocketConnectionVariable",
        "WebSocketClosedError",
        "WebSocketConnectError",
        "WebSocketOpenerError",
        "resolve_url_template",
    )
    imports.add(
        runtime_module(options), "WebSocketFailedError", "WebSocketRefusedError"
    )
    typed = any(socket.client_message is not None for socket in ir.sockets)
    generic = typed or any(
        socket.message_types in UNTYPED_SOCKETS for socket in ir.sockets
    )
    if generic:
        imports.add("typing", "Any", "Generic", "cast")
        imports.add("typing_extensions", "TypeVar")
    if typed:
        imports.add("pydantic", "TypeAdapter", "ValidationError")
        imports.add("pydantic_core", "PydanticSerializationError")
        for socket in ir.sockets:
            for message in (socket.client_message, socket.server_message):
                if message is not None:
                    imports.add(f"{options.package}.models", *model_names(message))
    body = render_template(
        "python/sockets.py.j2",
        filters=template_filters(imports, options).mapping(),
        sockets=ir.sockets,
        typed=typed,
        generic=generic,
    )
    body = collapse_blank_lines(body)
    return render_module(options, imports, body)


def render_errors(
    ir: ClientIr, options: PythonClientOptions, *, embedded: bool = False
) -> str:
    imports = Imports(relative_to=options.package)
    imports.add("typing", "Any")
    imports.add("pydantic", "TypeAdapter", "ValidationError")
    imports.add(
        runtime_module(options),
        "WebSocketRemoteError",
        "ProblemError",
        "ProtocolError",
        "parse_problem",
    )
    errors = []
    seen: set[str] = set()
    for route in chain[RouteDecl | MessageStreamDecl](
        ir.operations, ir.message_streams
    ):
        for error in route.errors:
            if error.name is None or error.name in seen:
                continue
            seen.add(error.name)
            if embedded:
                imports.add(
                    "..contracts", "WebSocket" + schema_name(error.code) + "Error"
                )
            elif error.data is not None:
                imports.add("pydantic", "TypeAdapter")
                imports.add(f"{options.package}.models", *model_names(error.data))
            errors.append(error)
    body = render_template(
        "python/errors.py.j2",
        filters=template_filters(imports, options).mapping(),
        errors=errors,
        embedded=embedded,
    )
    body = collapse_blank_lines(body.lstrip("\n"))
    return render_module(options, imports, body)


def render_bindings(
    options: PythonClientOptions,
    bound: Mapping[SocketProtocolName, SocketBinding],
) -> dict[str, str]:
    files = {"bindings/__init__.py": render_module(options, Imports(), "")}
    for binding in bound.values():
        files[f"bindings/{binding.module}.py"] = render_module(
            options, Imports(), binding.source
        )
    return files
