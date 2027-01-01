import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from itertools import chain

from fastapi_canon.codegen import (
    SharedModels,
    pascal_case,
    schema_name,
    typescript_identifier,
)
from fastapi_canon.codegen.schema_emitter import property_name
from fastapi_canon.websockets.codegen.bindings import SocketBinding
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ClientIr,
    EnumDecl,
    MessageStreamDecl,
    ModelDecl,
    RouteDecl,
    SocketDecl,
    call_inputs,
    connect_variables,
)
from fastapi_canon.websockets.codegen.names import (
    NamespaceViewNode,
    client_view,
    walk_namespaces,
    walk_namespaces_postorder,
)
from fastapi_canon.websockets.codegen.options import (
    SocketProtocolName,
    TypeScriptClientOptions,
    bind_sockets,
)
from fastapi_canon.websockets.codegen.templating import render_template

from .naming import (
    api_class_name,
    api_file,
    input_models,
    referenced_models,
    route_key,
    route_models,
)
from .signatures import (
    bound_socket,
    is_discriminator,
    is_null,
    method_signature,
    socket_handle_endpoint,
    socket_signature,
    socket_type,
    stream_connection,
    stream_connections,
    stream_endpoint,
    stream_signature,
    ts_type,
)
from .syntax import (
    TS_WIDTH,
    array,
    comment,
    connection_subprotocols,
    enum_type_alias,
    esm_imports,
    schema_array,
    ts_literal,
    type_import,
    union_alias,
    value_import,
)
from .validation import validate


def render_files(
    ir: ClientIr,
    options: TypeScriptClientOptions,
    *,
    shared_models: SharedModels | None = None,
) -> dict[str, str]:
    view = client_view(ir)
    client_name = _client_name(ir, options)
    validate(ir, view, client_name=client_name)
    bound = bind_sockets(
        ir.sockets, options.bindings, "typescript", contract=options.contract
    )
    renderer = _Renderer(ir, view, options, client_name, bound)
    files = {
        "problem.ts": renderer.module('export * from "../problem.ts";'),
        "core.ts": renderer.core(),
        "client.ts": renderer.client(),
        "index.ts": renderer.index(),
    }
    if ir.declarations:
        files["models.ts"] = renderer.models(shared_models)
    if ir.operations or ir.message_streams:
        files["routes.ts"] = renderer.routes()
    files["errors.ts"] = renderer.errors()
    if ir.connections:
        files["endpoints.ts"] = renderer.endpoints()
    if ir.binary_streams:
        files["streams.ts"] = renderer.streams()
    if ir.sockets:
        files["sockets.ts"] = renderer.sockets()
    for binding in bound.values():
        files[f"bindings/{binding.module}.ts"] = renderer.module(binding.source.strip())
    files["transport.ts"] = renderer.transport()
    if view.children:
        files["namespaces.ts"] = renderer.namespaces_index()
        for node in view.children:
            files[api_file(node)] = renderer.api(node)
    return {path: esm_imports(content, path, files) for path, content in files.items()}


@dataclass(frozen=True, slots=True, kw_only=True)
class _TemplateFilters:
    all_optional: Callable[..., object]
    api_class: Callable[..., object]
    array: Callable[..., object]
    comment: Callable[..., object]
    message_signature: Callable[..., object]
    message_call: Callable[..., object]
    enum_decl: Callable[..., object]
    enum_type_alias: Callable[..., object]
    identifier: Callable[..., object]
    literal: Callable[..., object]
    model_decl: Callable[..., object]
    null_type: Callable[..., object]
    operation_signature: Callable[..., object]
    operation_call: Callable[..., object]
    optional_field: Callable[..., object]
    property: Callable[..., object]
    socket_handle_endpoint: Callable[..., object]
    schema_array: Callable[..., object]
    socket_handle_signature: Callable[..., object]
    socket_handle_connect: Callable[..., object]
    route_access: Callable[..., object]
    route_key: Callable[..., object]
    route_params: Callable[..., object]
    schema_name: Callable[..., object]
    stream_endpoint: Callable[..., object]
    stream_signature: Callable[..., object]
    stream_connection: Callable[..., object]
    subprotocols: Callable[..., object]
    type: Callable[..., object]
    union_alias: Callable[..., object]

    def mapping(self) -> Mapping[str, Callable[..., object]]:
        return {field.name: getattr(self, field.name) for field in fields(self)}


class _Renderer:
    def __init__(
        self,
        ir: ClientIr,
        view: NamespaceViewNode,
        options: TypeScriptClientOptions,
        client_name: str,
        bound: Mapping[SocketProtocolName, SocketBinding],
    ) -> None:
        self._ir = ir
        self._root_operations = view.operations
        self._nodes = view.children
        self._root_events = view.message_streams
        self._root_streams = view.streams
        self._root_sockets = view.sockets
        self._bound = bound
        self._options = options
        self._client_name = client_name

    def models(self, shared_models: SharedModels | None) -> str:
        lines = []
        local = []
        for decl in self._ir.declarations:
            if shared_models is None or decl.name not in shared_models.names:
                local.append(decl)
                continue
            name = schema_name(decl.name)
            lines.append(shared_models.alias(name, decl.name))
            if isinstance(decl, EnumDecl):
                members = {member.name: member.value for member in decl.members}
                lines.append(f"export const {name} = {json.dumps(members)} as const;")
        if local:
            lines.append(self._template("models", declarations=local))
        return self.module("\n".join(lines))

    def namespaces_index(self) -> str:
        return self.module(self._template("namespace_index", nodes=self._nodes))

    def routes(self) -> str:
        model_names = route_models(self._ir.operations)
        model_names.update(
            chain.from_iterable(
                referenced_models(event.payload) for event in self._ir.message_streams
            )
        )
        return self.module(
            self._template(
                "routes",
                routes=self._ir.operations,
                message_streams=self._ir.message_streams,
                model_import=(
                    type_import(model_names, "./models") if model_names else ""
                ),
            )
        )

    def core(self) -> str:
        body = render_template(
            "typescript/core.ts.j2",
            binary_streams=bool(self._ir.binary_streams),
            sockets=bool(self._ir.sockets),
        ).rstrip()
        return self.module(body)

    def transport(self) -> str:
        return self.module(render_template("typescript/transport.ts.j2").rstrip())

    def streams(self) -> str:
        return self.module(
            self._template(
                "streams",
                streams=self._ir.binary_streams,
            )
        )

    def sockets(self) -> str:
        body = self._template(
            "sockets",
            sockets=self._ir.sockets,
        )
        bound = [
            bound_socket(socket)
            for socket in self._ir.sockets
            if self._socket_binding(socket) is not None
            and socket.client_message is not None
        ]
        if bound:
            body += "\n\nexport type BoundSockets = {\n" + "\n".join(bound) + "\n};"
        return self.module(body)

    def api(self, root_node: NamespaceViewNode) -> str:  # noqa: C901, PLR0912 -- renders one file from top to bottom
        root = "../"
        nodes = tuple(walk_namespaces((root_node,)))
        core_types = ["WebSocketClientCore"]
        if any(node.message_streams for node in nodes):
            core_types.append("WebSocketStream")
        if any(node.operations for node in nodes):
            core_types.append("WebSocketRequestOptions")
        imports = [type_import(core_types, f"{root}core")]
        if any(node.streams for node in nodes):
            imports.append(
                value_import(
                    [
                        *stream_connections(
                            chain.from_iterable(node.streams for node in nodes)
                        ),
                        "binaryStreams",
                        "resolveStreamEndpoint",
                    ],
                    f"{root}streams",
                )
            )
        if any(node.sockets for node in nodes):
            imports.append(
                value_import(
                    ["Socket", "sockets", "resolveSocketEndpoint"],
                    f"{root}sockets",
                )
            )
            imports.extend(
                self._binding_imports(
                    chain.from_iterable(node.sockets for node in nodes), root
                )
            )
        route_imports = []
        if any(node.operations for node in nodes):
            route_imports.append("routes")
        if any(node.message_streams for node in nodes):
            route_imports.append("messageStreams")
        if route_imports:
            imports.append(value_import(route_imports, f"{root}routes"))
        model_names: set[str] = set()
        for node in nodes:
            for socket in node.sockets:
                for message in (socket.client_message, socket.server_message):
                    if message is not None:
                        model_names.update(referenced_models(message))
            for item in chain[BinaryStreamDecl | SocketDecl](
                node.streams, node.sockets
            ):
                model_names.update(input_models(*call_inputs(item)))
            model_names.update(route_models(node.operations))
            model_names.update(
                chain.from_iterable(
                    referenced_models(event.payload) for event in node.message_streams
                )
            )
            model_names.update(
                schema_name(event.params_model)
                for event in node.message_streams
                if event.params_model is not None
            )
        if model_names:
            imports.append(type_import(model_names, f"{root}models"))
        body = self._template(
            "api",
            imports=imports,
            nodes=tuple(walk_namespaces_postorder((root_node,))),
        )
        return self.module(body)

    def client(self) -> str:  # noqa: C901, PLR0912 -- renders one file from top to bottom
        core_imports = [
            "WebSocketClientCore",
            "type WebSocketClientMiddleware",
            "type WebSocketConnectionState",
            "type WebSocketStreamOverflowHandler",
            "type ClientTransport",
            "type WebSocketTransportSource",
            "type EndpointValues",
        ]
        if self._root_events:
            core_imports.append("type WebSocketStream")
        if self._root_operations:
            core_imports.append("type WebSocketRequestOptions")
        core_imports.insert(1, "WebSocketTransportPool")
        imports = [value_import(core_imports, "./core")]
        if self._ir.binary_streams:
            stream_imports = ["type BinaryStreamOpener"]
            if self._root_streams:
                stream_imports = [
                    *stream_connections(self._root_streams),
                    "binaryStreams",
                    "resolveStreamEndpoint",
                    *stream_imports,
                ]
            stream_imports = [
                "BinaryWebSocketStream",
                *stream_imports,
                "type BinaryWebSocketFactory",
            ]
            imports.append(value_import(stream_imports, "./streams"))
        if self._ir.sockets:
            socket_imports = ["type SocketOpener"]
            if self._root_sockets:
                socket_imports = [
                    "Socket",
                    "sockets",
                    "resolveSocketEndpoint",
                    *socket_imports,
                ]
            socket_imports = [
                "SocketConnectionStream",
                *socket_imports,
                "type SocketConnectionFactory",
            ]
            imports.append(value_import(socket_imports, "./sockets"))
            imports.extend(self._binding_imports(self._root_sockets, "./"))
        route_imports = []
        if self._root_operations:
            route_imports.append("routes")
        if self._root_events:
            route_imports.append("messageStreams")
        if route_imports:
            imports.append(value_import(route_imports, "./routes"))
        models = route_models(self._root_operations)
        for socket in self._root_sockets:
            for message in (socket.client_message, socket.server_message):
                if message is not None:
                    models.update(referenced_models(message))
        models.update(
            chain.from_iterable(
                referenced_models(event.payload) for event in self._root_events
            )
        )
        models.update(
            schema_name(event.params_model)
            for event in self._root_events
            if event.params_model is not None
        )
        variables = connect_variables(self._ir)
        models.update(input_models(*variables))
        for item in chain[BinaryStreamDecl | SocketDecl](
            self._root_streams, self._root_sockets
        ):
            models.update(input_models(*call_inputs(item)))
        if models:
            imports.append(type_import(models, "./models"))
        if self._ir.connections:
            endpoint_imports = ["type ConnectionName"]
            endpoint_imports = [
                "resolveEndpoints",
                "type EndpointOverrides",
                *endpoint_imports,
            ]
            imports.append(value_import(endpoint_imports, "./endpoints"))
        imports.extend(
            [
                "import {",
                "  WebSocketTransport,",
                "  type WebSocketFactory,",
                "  type WebSocketCredentialsProvider,",
                *(
                    ["  resolveWebSocketCredentials,"]
                    if self._ir.binary_streams or self._ir.sockets
                    else []
                ),
                '} from "./transport";',
            ]
        )
        if self._nodes:
            api_classes = [api_class_name(node.path) for node in self._nodes]
            imports.append(value_import(api_classes, "./namespaces"))
        body = self._template(
            "client",
            imports=imports,
            client_name=self._client_name,
            connections=self._ir.connections,
            variables=variables,
            nodes=self._nodes,
            operations=self._root_operations,
            message_streams=self._root_events,
            streams=self._root_streams,
            binary_streams=self._ir.binary_streams,
            root_sockets=self._root_sockets,
            sockets=self._ir.sockets,
            heartbeat=self._ir.heartbeat,
            request_metadata=self._ir.request_metadata,
        )
        return self.module(body)

    def endpoints(self) -> str:
        models = input_models(
            *chain.from_iterable(item.variables for item in self._ir.connections)
        )
        return self.module(
            self._template(
                "endpoints",
                connections=self._ir.connections,
                model_import=type_import(models, "./models") if models else "",
            )
        )

    def errors(self) -> str:
        routes = chain[RouteDecl | MessageStreamDecl](
            self._ir.operations, self._ir.message_streams
        )
        named = {
            error.name: error
            for error in chain.from_iterable(route.errors for route in routes)
            if error.name is not None
        }
        model_names = set(
            chain.from_iterable(
                referenced_models(error.data)
                for error in named.values()
                if error.data is not None
            )
        )
        model_import = type_import(model_names, "./models") if model_names else ""
        return self.module(
            self._template(
                "errors",
                errors=tuple(named.values()),
                model_import=model_import,
            )
        )

    def index(self) -> str:
        body = self._template(
            "index",
            client_name=self._client_name,
            connections=self._ir.connections,
            nodes=self._nodes,
            routes=bool(self._ir.operations),
            message_streams=self._ir.message_streams,
            binary_streams=self._ir.binary_streams,
            sockets=self._ir.sockets,
            models=bool(self._ir.declarations),
        )
        return self.module(body)

    def module(self, body: str) -> str:
        while "\n\n\n" in body:
            body = body.replace("\n\n\n", "\n\n")
        return render_template(
            "typescript/module.ts.j2",
            source=self._options.source,
            body=body,
        )

    def _template(self, name: str, **context: object) -> str:
        return render_template(
            f"typescript/{name}.ts.j2",
            filters=self._filters().mapping(),
            **context,
        ).rstrip()

    def _filters(self) -> _TemplateFilters:
        return _TemplateFilters(
            all_optional=lambda parameters: (
                not any(parameter.required for parameter in parameters)
            ),
            api_class=api_class_name,
            array=array,
            comment=comment,
            message_signature=method_signature,
            message_call=self._message_stream_call,
            enum_decl=lambda declaration: isinstance(declaration, EnumDecl),
            enum_type_alias=enum_type_alias,
            identifier=typescript_identifier,
            literal=ts_literal,
            model_decl=lambda declaration: isinstance(declaration, ModelDecl),
            null_type=is_null,
            operation_signature=method_signature,
            operation_call=self._operation_call,
            optional_field=lambda field: (
                not field.required and not is_discriminator(field.name, field.type)
            ),
            property=property_name,
            socket_handle_endpoint=socket_handle_endpoint,
            schema_array=schema_array,
            socket_handle_signature=self._socket_handle_signature,
            socket_handle_connect=self._socket_handle_connect,
            route_access=lambda route: f"routes.{route_key(route)}",
            route_key=route_key,
            route_params=lambda route: (
                "undefined"
                if route.params_model is None
                else schema_name(route.params_model)
            ),
            schema_name=schema_name,
            stream_endpoint=stream_endpoint,
            stream_signature=stream_signature,
            stream_connection=stream_connection,
            subprotocols=connection_subprotocols,
            type=ts_type,
            union_alias=union_alias,
        )

    def _binding_imports(self, sockets: Iterable[SocketDecl], root: str) -> list[str]:
        modules: dict[str, SocketBinding] = {}
        for socket in sockets:
            binding = self._socket_binding(socket)
            if binding is not None:
                modules.setdefault(binding.module, binding)
        return [
            f"import * as socketBinding_{binding.module} "
            f'from "{root}bindings/{binding.module}";'
            for binding in modules.values()
        ]

    def _socket_handle_signature(self, socket: SocketDecl) -> str:
        binding = self._socket_binding(socket)
        session = (
            socket_type(socket)
            if binding is None
            else f"socketBinding_{binding.module}.{binding.session}"
        )
        options = (
            None
            if binding is None or binding.options is None
            else f"socketBinding_{binding.module}.{binding.options}"
        )
        return socket_signature(socket, f"Promise<{session}>", options_type=options)

    def _socket_handle_connect(self, socket: SocketDecl) -> str:
        binding = self._socket_binding(socket)
        constructor = "new Socket"
        parameters = ["transport", "endpoint"]
        if socket.client_message is not None:
            constructor = f"new {socket_type(socket)}"
            parameters.append("true")
        elif binding is None:
            constructor = f"new {socket_type(socket)}"
        create = f"{constructor}({', '.join(parameters)})"
        if binding is None:
            inline = f"      (transport, endpoint) => {create},"
            if len(inline) <= TS_WIDTH:
                return inline
            if len(f"        {create},") <= TS_WIDTH:
                return f"      (transport, endpoint) =>\n        {create},"
            wrapped = "".join(f"          {item},\n" for item in parameters)
            return (
                f"      (transport, endpoint) =>\n        {constructor}(\n"
                f"{wrapped}        ),"
            )
        open_binding = f"socketBinding_{binding.module}.{binding.open}"
        args = [create] if binding.options is None else [create, "options"]
        invocation = f"{open_binding}({', '.join(args)}),"
        inline = f"      (transport, endpoint) => {invocation}"
        if len(inline) <= TS_WIDTH:
            return inline
        if len(invocation) + 8 > TS_WIDTH:
            arguments = "".join(f"          {arg},\n" for arg in args)
            invocation = f"{open_binding}(\n{arguments}        ),"
        return f"      (transport, endpoint) =>\n        {invocation}"

    def _socket_binding(self, socket: SocketDecl) -> SocketBinding | None:
        if socket.protocol is None:
            return None
        return self._bound.get(socket.protocol.name)

    def _message_stream_call(self, event: MessageStreamDecl) -> str:
        receiver = "this.#core"
        arguments = [
            f"messageStreams.{route_key(event)}",
            "params" if event.params_model is not None else "undefined",
            "options",
        ]
        statement = f"    return {receiver}.openMessageStream"
        inline = f"{statement}({', '.join(arguments)});"
        if len(inline) <= TS_WIDTH:
            return inline
        return (
            f"{statement}(\n"
            + "".join(f"      {item},\n" for item in arguments)
            + "    );"
        )

    def _operation_call(self, route: RouteDecl) -> str:
        core = "this.#core"
        prefix = "await" if is_null(route.result) else "return"
        params = "undefined"
        if route.params or route.accepts_extra_params:
            params = "params"
        elif route.params_model is not None and not route.params_optional:
            params = "{}"
        arguments = [
            f"routes.{route_key(route)}",
            params,
            "options",
        ]
        statement = f"    {prefix} {core}.request"
        inline = f"{statement}({', '.join(arguments)});"
        if len(inline) <= 80:
            return inline
        return (
            f"{statement}(\n"
            + "".join(f"      {arg},\n" for arg in arguments)
            + "    );"
        )


def _client_name(ir: ClientIr, options: TypeScriptClientOptions) -> str:
    return options.client_name or f"{pascal_case(ir.title)}Client"
