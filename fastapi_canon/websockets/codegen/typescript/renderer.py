import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from itertools import chain

from fastapi_canon.codegen import SharedModels, problem_runtime
from fastapi_canon.websockets.codegen.bindings import (
    SocketBinding,
    SocketProtocolName,
    bind_sockets,
)
from fastapi_canon.websockets.codegen.ir import (
    ClientIr,
    EnumDecl,
    ModelDecl,
    NotificationDecl,
    RouteDecl,
    SocketDecl,
    connect_variables,
)
from fastapi_canon.websockets.codegen.names import (
    ClientView,
    NamespaceViewNode,
    client_view,
    pascal_case,
    walk_namespaces,
    walk_namespaces_postorder,
)
from fastapi_canon.websockets.codegen.options import TypeScriptClientOptions
from fastapi_canon.websockets.codegen.templating import render_template

from .naming import (
    api_class_name,
    api_file,
    property_key,
    referenced_models,
    route_key,
    route_models,
    schema_name,
    typescript_identifier,
)
from .signatures import (
    bound_socket,
    is_discriminator,
    is_null,
    method_signature,
    socket_handle_endpoint,
    socket_signature,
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
    enum_type_alias,
    esm_imports,
    schema_array,
    server_subprotocols,
    server_variable_type,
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
    view = client_view(ir, api_root=options.api_root, api_names=options.api_names)
    client_name = _client_name(ir, options)
    validate(ir, view, options=options, client_name=client_name)
    bound = bind_sockets(
        ir.sockets, options.bindings, "typescript", contract=options.contract
    )
    renderer = _Renderer(ir, view, options, client_name, bound)
    files = {
        "problem.ts": renderer.module(
            problem_runtime("typescript").split("\n", 1)[1].strip()
        ),
        "core.ts": renderer.core(app_sdk=shared_models is not None),
        "client.ts": renderer.client(),
        "index.ts": renderer.index(),
    }
    if ir.declarations:
        files["models.ts"] = renderer.models(shared_models)
    if ir.operations or ir.notifications:
        files["routes.ts"] = renderer.routes()
    files["errors.ts"] = renderer.errors()
    if ir.servers:
        files["endpoints.ts"] = renderer.endpoints()
    if ir.binary_streams:
        files["streams.ts"] = renderer.streams()
    if ir.sockets:
        files["sockets.ts"] = renderer.sockets()
    for binding in bound.values():
        files[f"bindings/{binding.module}.ts"] = renderer.module(binding.source.strip())
    if options.with_transport == "websocket":
        files["transport.ts"] = renderer.transport()
    if view.nodes:
        files["namespaces/index.ts"] = renderer.namespaces_index()
        for node in view.nodes:
            files[api_file(node)] = renderer.api(node)
    return {path: esm_imports(content, path, files) for path, content in files.items()}


@dataclass(frozen=True, slots=True, kw_only=True)
class _TemplateFilters:
    all_optional: Callable[..., object]
    api_class: Callable[..., object]
    array: Callable[..., object]
    comment: Callable[..., object]
    compact_notification: Callable[..., object]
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
    server_variable_type: Callable[..., object]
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
        view: ClientView,
        options: TypeScriptClientOptions,
        client_name: str,
        bound: Mapping[SocketProtocolName, SocketBinding],
    ) -> None:
        self._ir = ir
        self.root_operations = view.root_operations
        self.nodes = view.nodes
        self.root_events = view.root_notifications
        self.root_streams = view.root_streams
        self.root_sockets = view.root_sockets
        self._bound = bound
        self.options = options
        self.client_name = client_name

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
        lines.append(self._template("models", declarations=local))
        return self.module("\n".join(lines))

    def namespaces_index(self) -> str:
        return self.module(self._template("namespace_index", nodes=self.nodes))

    def routes(self) -> str:
        model_names = route_models(self._ir.operations)
        model_names.update(
            chain.from_iterable(
                referenced_models(event.payload) for event in self._ir.notifications
            )
        )
        return self.module(
            self._template(
                "routes",
                routes=self._ir.operations,
                notifications=self._ir.notifications,
                model_import=(
                    type_import(model_names, "./models") if model_names else ""
                ),
            )
        )

    def core(self, *, app_sdk: bool) -> str:
        body = render_template(
            "typescript/core.ts.j2",
            app_sdk=app_sdk,
            transport_module=json.dumps(self._transport_module()),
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
                with_websocket=self.options.with_transport == "websocket",
            )
        )

    def sockets(self) -> str:
        body = self._template(
            "sockets",
            sockets=self._ir.sockets,
            with_websocket=self.options.with_transport == "websocket",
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

    def api(self, root_node: NamespaceViewNode) -> str:
        root = "../"
        nodes = tuple(walk_namespaces((root_node,)))
        core_types = ["RpcClientCore"]
        notifications = chain.from_iterable(node.notifications for node in nodes)
        if any(event.subscription for event in notifications):
            core_types.append("RpcStream")
        if any(node.operations for node in nodes):
            core_types.append("RpcRequestOptions")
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
        if any(node.notifications for node in nodes):
            route_imports.append("notifications")
        if route_imports:
            imports.append(value_import(route_imports, f"{root}routes"))
        model_names: set[str] = set()
        for node in nodes:
            for socket in node.sockets:
                for message in (socket.client_message, socket.server_message):
                    if message is not None:
                        model_names.update(referenced_models(message))
            model_names.update(route_models(node.operations))
            model_names.update(
                chain.from_iterable(
                    referenced_models(event.payload) for event in node.notifications
                )
            )
            model_names.update(
                schema_name(event.params_model)
                for event in node.notifications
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

    def client(self) -> str:
        core_imports = [
            "RpcClientCore",
            "type RpcClientMiddleware",
            "type RpcConnectionState",
            "type RpcNotificationOverflowHandler",
            "type RpcTransport",
            "type RpcTransportSource",
        ]
        if any(event.subscription for event in self.root_events):
            core_imports.append("type RpcStream")
        if self.root_operations:
            core_imports.append("type RpcRequestOptions")
        if self.options.with_transport == "websocket":
            core_imports.insert(1, "RpcTransportPool")
        imports = [value_import(core_imports, "./core")]
        if self._ir.binary_streams:
            stream_imports = ["type BinaryStreamOpener"]
            if self.root_streams:
                stream_imports = [
                    *stream_connections(self.root_streams),
                    "binaryStreams",
                    "resolveStreamEndpoint",
                    *stream_imports,
                ]
            if self.options.with_transport == "websocket":
                stream_imports = [
                    "BinaryWebSocketStream",
                    *stream_imports,
                    "type BinaryWebSocketFactory",
                ]
            imports.append(value_import(stream_imports, "./streams"))
        if self._ir.sockets:
            socket_imports = ["type SocketOpener"]
            if self.root_sockets:
                socket_imports = [
                    "Socket",
                    "sockets",
                    "resolveSocketEndpoint",
                    *socket_imports,
                ]
            if self.options.with_transport == "websocket":
                socket_imports = [
                    "SocketConnectionStream",
                    *socket_imports,
                    "type SocketConnectionFactory",
                ]
            imports.append(value_import(socket_imports, "./sockets"))
            imports.extend(self._binding_imports(self.root_sockets, "./"))
        route_imports = []
        if self.root_operations:
            route_imports.append("routes")
        if self.root_events:
            route_imports.append("notifications")
        if route_imports:
            imports.append(value_import(route_imports, "./routes"))
        models = route_models(self.root_operations)
        for socket in self.root_sockets:
            for message in (socket.client_message, socket.server_message):
                if message is not None:
                    models.update(referenced_models(message))
        models.update(
            chain.from_iterable(
                referenced_models(event.payload) for event in self.root_events
            )
        )
        models.update(
            schema_name(event.params_model)
            for event in self.root_events
            if event.params_model is not None
        )
        if models:
            imports.append(type_import(models, "./models"))
        if self._ir.servers:
            endpoint_imports = ["type ServerName"]
            if self.options.with_transport == "websocket":
                endpoint_imports = [
                    "resolveEndpoints",
                    "type EndpointOverrides",
                    *endpoint_imports,
                ]
            imports.append(value_import(endpoint_imports, "./endpoints"))
        if self.options.with_transport == "websocket":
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
        if self.nodes:
            api_classes = [api_class_name(node.path) for node in self.nodes]
            imports.append(value_import(api_classes, "./namespaces"))
        body = self._template(
            "client",
            imports=imports,
            client_name=self.client_name,
            servers=self._ir.servers,
            variables=connect_variables(self._ir),
            nodes=self.nodes,
            operations=self.root_operations,
            notifications=self.root_events,
            streams=self.root_streams,
            binary_streams=self._ir.binary_streams,
            root_sockets=self.root_sockets,
            sockets=self._ir.sockets,
            with_websocket=self.options.with_transport == "websocket",
            heartbeat=self._ir.heartbeat,
            request_metadata=self._ir.request_metadata,
        )
        return self.module(body)

    def endpoints(self) -> str:
        return self.module(self._template("endpoints", servers=self._ir.servers))

    def errors(self) -> str:
        routes = chain[RouteDecl | NotificationDecl](
            self._ir.operations, self._ir.notifications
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
            client_name=self.client_name,
            servers=self._ir.servers,
            with_websocket=self.options.with_transport == "websocket",
            nodes=self.nodes,
            routes=bool(self._ir.operations),
            notifications=self._ir.notifications,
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
            source=self.options.source,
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
            compact_notification=self._compact_notification,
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
            property=property_key,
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
            server_variable_type=server_variable_type,
            stream_endpoint=stream_endpoint,
            stream_signature=stream_signature,
            stream_connection=stream_connection,
            subprotocols=server_subprotocols,
            type=ts_type,
            union_alias=union_alias,
        )

    def _compact_notification(
        self,
        event: NotificationDecl,
        root: bool,
    ) -> bool:
        receiver = "this.#rpc"
        call = f"    return {receiver}.notifications(notifications.{route_key(event)});"
        return len(call) <= 80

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
            "Socket"
            if binding is None
            else f"socketBinding_{binding.module}.{binding.session}"
        )
        if binding is None and socket.client_message is not None:
            assert socket.server_message is not None
            session = (
                f"Socket<{ts_type(socket.server_message)}, "
                f"{ts_type(socket.client_message)}>"
            )
        options = (
            None
            if binding is None or binding.options is None
            else f"socketBinding_{binding.module}.{binding.options}"
        )
        return socket_signature(socket, f"Promise<{session}>", options_type=options)

    def _socket_handle_connect(self, socket: SocketDecl) -> str:
        binding = self._socket_binding(socket)
        create = "new Socket(transport, endpoint)"
        if socket.client_message is not None:
            assert socket.server_message is not None
            create = (
                f"new Socket<{ts_type(socket.server_message)}, "
                f"{ts_type(socket.client_message)}>(transport, endpoint, true)"
            )
        if binding is None:
            inline = f"      (transport, endpoint) => {create},"
            if len(inline) <= TS_WIDTH:
                return inline
            if len(f"        {create},") <= TS_WIDTH:
                return f"      (transport, endpoint) =>\n        {create},"
            constructor = create.removesuffix("(transport, endpoint, true)")
            return (
                f"      (transport, endpoint) =>\n        {constructor}(\n"
                "          transport,\n          endpoint,\n          true,\n        ),"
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

    def _message_stream_call(self, event: NotificationDecl, root: bool) -> str:
        receiver = "this.#rpc"
        arguments = [
            f"notifications.{route_key(event)}",
            "params" if event.params_model is not None else "undefined",
            "options?.signal",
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

    def _operation_call(self, route: RouteDecl, root: bool) -> str:
        rpc = "this.#rpc"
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
        statement = f"    {prefix} {rpc}.request"
        inline = f"{statement}({', '.join(arguments)});"
        if len(inline) <= 80:
            return inline
        return (
            f"{statement}(\n"
            + "".join(f"      {arg},\n" for arg in arguments)
            + "    );"
        )

    def _transport_module(self) -> str:
        if self.options.with_transport == "websocket":
            return "./transport"
        return self.options.transport_module


def _client_name(ir: ClientIr, options: TypeScriptClientOptions) -> str:
    return options.client_name or f"{pascal_case(ir.title)}Client"
