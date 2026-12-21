import json
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from itertools import chain

from fastapi_canon.codegen.problems import problem_runtime
from fastapi_canon.codegen.schema_emitter import SharedModels
from fastapi_canon.websockets.codegen.bindings import (
    SocketBinding,
    SocketProtocolName,
    bind_sockets,
)
from fastapi_canon.websockets.codegen.ir import (
    BinaryStreamDecl,
    ClientIr,
    EnumDecl,
    EnumLiteralType,
    ListType,
    LiteralType,
    MapType,
    ModelDecl,
    NamedType,
    NotificationDecl,
    Primitive,
    PrimitiveType,
    RouteDecl,
    ServerDecl,
    ServerVariableDecl,
    SocketDecl,
    TypeExpr,
    UnionType,
    UnsupportedSchemaError,
    connect_variables,
    named_types,
)
from fastapi_canon.websockets.codegen.names import (
    NameBinding,
    NamespaceViewNode,
    assert_unique_names,
    camel_case,
    client_view,
    pascal_case,
    validate_namespace_names,
    walk_namespaces,
    walk_namespaces_postorder,
)
from fastapi_canon.websockets.codegen.options import (
    TypeScriptClientOptions,
)
from fastapi_canon.websockets.codegen.templating import render_template


def render_files(
    ir: ClientIr,
    options: TypeScriptClientOptions,
    *,
    shared_models: SharedModels | None = None,
) -> dict[str, str]:
    view = client_view(ir, api_root=options.api_root, api_names=options.api_names)
    client_name = _client_name(ir, options)
    _validate(
        ir,
        view.root_operations,
        (*view.root_streams, *view.root_sockets),
        nodes=view.nodes,
        options=options,
        client_name=client_name,
    )
    bound = bind_sockets(
        ir.sockets, options.bindings, "typescript", contract=options.contract
    )
    renderer = _Renderer(
        ir,
        view.root_operations,
        view.nodes,
        view.root_notifications,
        view.root_streams,
        options,
        client_name,
        view.root_sockets,
        bound,
    )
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
            files[_api_file(node)] = renderer.api(node)
    return {path: _esm_imports(content, path, files) for path, content in files.items()}


def typescript_identifier(value: str) -> str:
    identifier = camel_case(value)
    if not identifier:
        raise UnsupportedSchemaError(
            f"Cannot derive a TypeScript identifier from {value!r}"
        )
    if identifier[0].isdigit():
        identifier = f"_{identifier}"
    if identifier in _RESERVED_WORDS:
        identifier = f"{identifier}_"
    return identifier


@dataclass(frozen=True, slots=True)
class RpcMethodSignature:
    params: str | None
    options: str
    returns: str

    @property
    def parameters(self) -> tuple[str, ...]:
        return (self.options,) if self.params is None else (self.params, self.options)

    @property
    def arguments(self) -> tuple[str, ...]:
        return ("options",) if self.params is None else ("params", "options")


def rpc_method_signature(
    op: RouteDecl | NotificationDecl, *, model_name: Callable[[str], str]
) -> RpcMethodSignature:
    params = None
    if op.params_model is not None and (
        isinstance(op, NotificationDecl) or op.params or op.accepts_extra_params
    ):
        model = model_name(op.params_model)
        if op.params_optional:
            params = f"params?: {model}"
        else:
            default = "" if any(p.required for p in op.params) else " = {}"
            params = f"params: {model}{default}"
    if isinstance(op, RouteDecl):
        options = "options?: RpcRequestOptions"
        result = "void" if _is_null(op.result) else _type(op.result, model_name)
    else:
        options = "options?: { readonly signal?: AbortSignal }"
        result = f"RpcStream<{_type(op.payload, model_name)}>"
    return RpcMethodSignature(params, options, f"Promise<{result}>")


def _esm_imports(content: str, path: str, files: Mapping[str, str]) -> str:
    def module(match: re.Match[str]) -> str:
        value = match.group(2)
        if not value.startswith(".") or value.endswith(".js"):
            return match.group(0)
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), value))
        if resolved + ".ts" in files:
            value += ".js"
        elif resolved + "/index.ts" in files:
            value += "/index.js"
        return match.group(1) + json.dumps(value) + match.group(3)

    return re.sub(r'(\bfrom\s+)["\']([^"\']+)["\'](;?)', module, content)


_TS_WIDTH = 80


class _Renderer:
    def __init__(
        self,
        ir: ClientIr,
        root_operations: tuple[RouteDecl, ...],
        nodes: tuple[NamespaceViewNode, ...],
        root_events: tuple[NotificationDecl, ...],
        root_streams: tuple[BinaryStreamDecl, ...],
        options: TypeScriptClientOptions,
        client_name: str,
        root_sockets: tuple[SocketDecl, ...] = (),
        bound: Mapping[SocketProtocolName, SocketBinding] | None = None,
    ) -> None:
        self._ir = ir
        self.root_operations = root_operations
        self.nodes = nodes
        self.root_events = root_events
        self.root_streams = root_streams
        self.root_sockets = root_sockets
        self._bound = bound if bound is not None else {}
        self.options = options
        self.client_name = client_name

    def models(self, shared_models: SharedModels | None) -> str:
        lines = []
        local = []
        for decl in self._ir.declarations:
            if shared_models is None or decl.name not in shared_models.names:
                local.append(decl)
                continue
            name = _schema_name(decl.name)
            lines.append(shared_models.alias(name, decl.name))
            if isinstance(decl, EnumDecl):
                members = {member.name: member.value for member in decl.members}
                lines.append(f"export const {name} = {json.dumps(members)} as const;")
        lines.append(self._template("models", declarations=local))
        return self.module("\n".join(lines))

    def namespaces_index(self) -> str:
        return self.module(self._template("namespace_index", nodes=self.nodes))

    def routes(self) -> str:
        model_names = _route_model_names(self._ir.operations)
        model_names.update(
            name
            for event in self._ir.notifications
            for name in _model_names(event.payload)
        )
        return self.module(
            self._template(
                "routes",
                routes=self._ir.operations,
                notifications=self._ir.notifications,
                model_import=(
                    _type_import(model_names, "./models") if model_names else ""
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
        entries = []
        for socket in self._ir.sockets:
            if self._socket_binding(socket) is None or socket.client_message is None:
                continue
            assert socket.server_message is not None
            incoming = _type(socket.server_message, _socket_model)
            outgoing = _type(socket.client_message, _socket_model)
            prefix = f"  {_property(socket.name)}: Socket<"
            entry = f"{prefix}{incoming}, {outgoing}>;"
            if len(entry) > _TS_WIDTH:
                entry = f"{prefix}\n    {incoming},\n    {outgoing}\n  >;"
            entries.append(entry)
        if entries:
            body += "\n\nexport type BoundSockets = {\n" + "\n".join(entries) + "\n};"
        return self.module(body)

    def api(self, root_node: NamespaceViewNode) -> str:
        root = "../"
        nodes = tuple(walk_namespaces((root_node,)))
        core_types = ["RpcClientCore"]
        if any(event.subscription for node in nodes for event in node.notifications):
            core_types.append("RpcStream")
        if any(node.operations for node in nodes):
            core_types.append("RpcRequestOptions")
        imports = [_type_import(core_types, f"{root}core")]
        if any(node.streams for node in nodes):
            imports.append(
                _value_import(
                    [
                        *_stream_connections(
                            stream for node in nodes for stream in node.streams
                        ),
                        "binaryStreams",
                        "resolveStreamEndpoint",
                    ],
                    f"{root}streams",
                )
            )
        if any(node.sockets for node in nodes):
            imports.append(
                _value_import(
                    ["Socket", "sockets", "resolveSocketEndpoint"],
                    f"{root}sockets",
                )
            )
            imports.extend(
                self._binding_imports(
                    (socket for node in nodes for socket in node.sockets), root
                )
            )
        route_imports = []
        if any(node.operations for node in nodes):
            route_imports.append("routes")
        if any(node.notifications for node in nodes):
            route_imports.append("notifications")
        if route_imports:
            imports.append(_value_import(route_imports, f"{root}routes"))
        model_names: set[str] = set()
        for node in nodes:
            for socket in node.sockets:
                for message in (socket.client_message, socket.server_message):
                    if message is not None:
                        model_names.update(_model_names(message))
            model_names.update(_route_model_names(node.operations))
            model_names.update(
                name
                for event in node.notifications
                for name in _model_names(event.payload)
            )
            model_names.update(
                _schema_name(event.params_model)
                for event in node.notifications
                if event.params_model is not None
            )
        if model_names:
            imports.append(_type_import(model_names, f"{root}models"))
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
        imports = [_value_import(core_imports, "./core")]
        if self._ir.binary_streams:
            stream_imports = ["type BinaryStreamOpener"]
            if self.root_streams:
                stream_imports = [
                    *_stream_connections(self.root_streams),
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
            imports.append(_value_import(stream_imports, "./streams"))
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
            imports.append(_value_import(socket_imports, "./sockets"))
            imports.extend(self._binding_imports(self.root_sockets, "./"))
        route_imports = []
        if self.root_operations:
            route_imports.append("routes")
        if self.root_events:
            route_imports.append("notifications")
        if route_imports:
            imports.append(_value_import(route_imports, "./routes"))
        models = _route_model_names(self.root_operations)
        for socket in self.root_sockets:
            for message in (socket.client_message, socket.server_message):
                if message is not None:
                    models.update(_model_names(message))
        models.update(
            name for event in self.root_events for name in _model_names(event.payload)
        )
        models.update(
            _schema_name(event.params_model)
            for event in self.root_events
            if event.params_model is not None
        )
        if models:
            imports.append(_type_import(models, "./models"))
        if self._ir.servers:
            endpoint_imports = ["type ServerName"]
            if self.options.with_transport == "websocket":
                endpoint_imports = [
                    "resolveEndpoints",
                    "type EndpointOverrides",
                    *endpoint_imports,
                ]
            imports.append(_value_import(endpoint_imports, "./endpoints"))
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
            api_classes = [_api_class(node.path) for node in self.nodes]
            imports.append(_value_import(api_classes, "./namespaces"))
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
        named = {
            error.name: error
            for route in chain[RouteDecl | NotificationDecl](
                self._ir.operations, self._ir.notifications
            )
            for error in route.errors
            if error.name is not None
        }
        model_names = {
            name
            for error in named.values()
            if error.data is not None
            for name in _model_names(error.data)
        }
        model_import = _type_import(model_names, "./models") if model_names else ""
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
            filters=self._filters(),
            **context,
        ).rstrip()

    def _filters(self) -> dict[str, Callable[..., object]]:
        return {
            "all_optional": lambda parameters: (
                not any(parameter.required for parameter in parameters)
            ),
            "api_class": _api_class,
            "array": _array,
            "comment": _comment,
            "compact_notification": self._compact_notification,
            "message_signature": _method_signature,
            "message_call": self._message_stream_call,
            "enum_decl": lambda declaration: isinstance(declaration, EnumDecl),
            "enum_type_alias": _enum_type_alias,
            "identifier": typescript_identifier,
            "literal": _ts_literal,
            "model_decl": lambda declaration: isinstance(declaration, ModelDecl),
            "null_type": _is_null,
            "operation_signature": _method_signature,
            "operation_call": self._operation_call,
            "optional_field": lambda field: (
                not field.required and not _is_discriminator(field.name, field.type)
            ),
            "property": _property,
            "socket_handle_endpoint": _socket_handle_endpoint,
            "schema_array": _schema_array,
            "socket_handle_signature": self._socket_handle_signature,
            "socket_handle_connect": self._socket_handle_connect,
            "socket_options": self._socket_options,
            "route_access": lambda route: f"routes.{_route_key(route)}",
            "route_key": _route_key,
            "route_params": lambda route: (
                "undefined"
                if route.params_model is None
                else _schema_name(route.params_model)
            ),
            "schema_name": _schema_name,
            "server_variable_type": _server_variable_type,
            "stream_endpoint": _stream_endpoint,
            "stream_signature": _stream_signature,
            "stream_connection": _stream_connection,
            "subprotocols": _server_subprotocols,
            "type": _type,
            "union_alias": _union_alias,
        }

    def _compact_notification(
        self,
        event: NotificationDecl,
        root: bool,
    ) -> bool:
        receiver = "this.#rpc"
        call = (
            f"    return {receiver}.notifications(notifications.{_route_key(event)});"
        )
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
                f"Socket<{_type(socket.server_message)}, "
                f"{_type(socket.client_message)}>"
            )
        return _socket_signature(
            socket, f"Promise<{session}>", options_type=self._socket_options(socket)
        )

    def _socket_options(self, socket: SocketDecl) -> str | None:
        binding = self._socket_binding(socket)
        if binding is None or binding.options is None:
            return None
        return f"socketBinding_{binding.module}.{binding.options}"

    def _socket_handle_connect(self, socket: SocketDecl) -> str:
        binding = self._socket_binding(socket)
        create = "new Socket(transport, endpoint)"
        if socket.client_message is not None:
            assert socket.server_message is not None
            create = (
                f"new Socket<{_type(socket.server_message)}, "
                f"{_type(socket.client_message)}>(transport, endpoint, true)"
            )
        if binding is None:
            inline = f"      (transport, endpoint) => {create},"
            if len(inline) <= _TS_WIDTH:
                return inline
            if len(f"        {create},") <= _TS_WIDTH:
                return f"      (transport, endpoint) =>\n        {create},"
            constructor = create.removesuffix("(transport, endpoint, true)")
            return (
                f"      (transport, endpoint) =>\n        {constructor}(\n"
                "          transport,\n          endpoint,\n          true,\n        ),"
            )
        open_binding = f"socketBinding_{binding.module}.{binding.open}"
        args = [create] if binding.options is None else [create, "local"]
        invocation = f"{open_binding}({', '.join(args)}),"
        inline = f"      (transport, endpoint) => {invocation}"
        if len(inline) <= _TS_WIDTH:
            return inline
        if len(invocation) + 8 > _TS_WIDTH:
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
            f"notifications.{_route_key(event)}",
            "params" if event.params_model is not None else "undefined",
            "options?.signal",
        ]
        statement = f"    return {receiver}.openMessageStream"
        inline = f"{statement}({', '.join(arguments)});"
        if len(inline) <= _TS_WIDTH:
            return inline
        return (
            f"{statement}(\n"
            + "".join(f"      {item},\n" for item in arguments)
            + "    );"
        )

    def _operation_call(self, route: RouteDecl, root: bool) -> str:
        rpc = "this.#rpc"
        prefix = "await" if _is_null(route.result) else "return"
        params = "undefined"
        if route.params or route.accepts_extra_params:
            params = "params"
        elif route.params_model is not None and not route.params_optional:
            params = "{}"
        arguments = [
            f"routes.{_route_key(route)}",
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


def _method_signature(op: RouteDecl | NotificationDecl) -> str:
    signature = rpc_method_signature(op, model_name=_schema_name)
    prefix = "async " if isinstance(op, RouteDecl) and _is_null(op.result) else ""
    name = f"  {prefix}{typescript_identifier(op.operation_name)}"
    suffix = f"): {signature.returns} {{"
    inline = f"{name}({', '.join(signature.parameters)}{suffix}"
    if len(inline) <= _TS_WIDTH:
        return inline
    body = "".join(f"    {p},\n" for p in signature.parameters)
    return f"{name}(\n{body}  {suffix}"


def _validate(
    ir: ClientIr,
    root_operations: tuple[RouteDecl, ...],
    root_streams: tuple[BinaryStreamDecl | SocketDecl, ...],
    *,
    nodes: tuple[NamespaceViewNode, ...],
    options: TypeScriptClientOptions,
    client_name: str,
) -> None:
    if options.with_transport not in {None, "websocket"}:
        raise UnsupportedSchemaError("with_transport must be None or 'websocket'")
    if options.with_transport == "websocket":
        if not ir.servers and not ir.socket_only:
            raise UnsupportedSchemaError(
                "with_transport='websocket' requires at least one OpenRPC server"
            )
        invalid = [
            server.name
            for server in ir.servers
            if server.transport is None or server.transport.type != "websocket"
        ]
        if invalid:
            raise UnsupportedSchemaError(
                "WebSocket generation requires websocket transport descriptors for: "
                + ", ".join(invalid)
            )
        if len(ir.servers) > 1:
            unassigned = [
                item.rpc_name
                for item in chain[RouteDecl | NotificationDecl](
                    ir.operations, ir.notifications
                )
                if item.server is None
            ]
            if unassigned:
                raise UnsupportedSchemaError(
                    "Routes need a server when generating multiple WebSocket "
                    "connections: " + ", ".join(unassigned)
                )
    if not _VALID_IDENTIFIER.fullmatch(client_name):
        raise UnsupportedSchemaError(
            f"client_name must be a valid TypeScript identifier: {client_name!r}"
        )
    assert_unique_names(
        "schemas",
        (
            NameBinding(declaration.name, _schema_name(declaration.name))
            for declaration in ir.declarations
        ),
    )
    for declaration in ir.declarations:
        generated_name = _schema_name(declaration.name)
        if generated_name in _RUNTIME_NAMES:
            raise UnsupportedSchemaError(
                f"Schema {declaration.name!r} collides with runtime import "
                f"{generated_name!r}"
            )
    for model in ir.models:
        assert_unique_names(
            f"model {model.name}",
            (
                NameBinding(field.name, typescript_identifier(field.name))
                for field in model.fields
            ),
        )
    client_members = [
        NameBinding("<client.close>", "close"),
        NameBinding("<client.closed>", "closed"),
        NameBinding("<client.state>", "state"),
        NameBinding("<client.states>", "states"),
        NameBinding("<client.droppedNotifications>", "droppedNotifications"),
        *(
            NameBinding(node.source_path[-1], typescript_identifier(node.segment))
            for node in nodes
        ),
        *(
            NameBinding(route.rpc_name, typescript_identifier(route.operation_name))
            for route in root_operations
        ),
        *(
            NameBinding(event.rpc_name, typescript_identifier(event.operation_name))
            for event in client_view(
                ir,
                api_root=options.api_root,
                api_names=options.api_names,
            ).root_notifications
        ),
        *(
            NameBinding(stream.rpc_name, typescript_identifier(stream.operation_name))
            for stream in root_streams
        ),
    ]
    client_members.append(NameBinding("<client.withTransports>", "withTransports"))
    if options.with_transport == "websocket":
        client_members.append(NameBinding("<client.connect>", "connect"))
        connect_options = [
            NameBinding("<connect.signal>", "signal"),
            *(NameBinding(option, option) for option in _CONNECT_OPTIONS),
            *(
                NameBinding(variable.name, typescript_identifier(variable.name))
                for variable in connect_variables(ir)
            ),
        ]
        if len(ir.servers) == 1:
            connect_options.append(NameBinding("<connect.url>", "url"))
        if ir.binary_streams:
            connect_options.extend(
                [
                    NameBinding("<connect.streamSocketFactory>", "streamSocketFactory"),
                    NameBinding("<connect.streamQueueSize>", "streamQueueSize"),
                ]
            )
        if ir.sockets:
            connect_options.extend(
                [
                    NameBinding(
                        "<connect.socketConnectionFactory>", "socketConnectionFactory"
                    ),
                    NameBinding("<connect.socketQueueSize>", "socketQueueSize"),
                ]
            )
        assert_unique_names("connect options", connect_options)
    assert_unique_names("root client", client_members)
    validate_namespace_names(nodes, typescript_identifier)
    for node in nodes:
        assert_unique_names(
            f"TypeScript namespace module {typescript_identifier(node.segment)!r}",
            (
                NameBinding(".".join(item.source_path), _api_class(item.path))
                for item in walk_namespaces((node,))
            ),
        )
    assert_unique_names(
        "servers",
        (
            NameBinding(server.name, typescript_identifier(server.name))
            for server in ir.servers
        ),
    )
    assert_unique_names(
        "binary streams",
        (
            NameBinding(stream.name, typescript_identifier(stream.name))
            for stream in ir.binary_streams
        ),
    )
    assert_unique_names(
        "sockets",
        (
            NameBinding(socket.name, typescript_identifier(socket.name))
            for socket in ir.sockets
        ),
    )
    for server in ir.servers:
        assert_unique_names(
            f"server {server.name}",
            (
                NameBinding(variable.name, typescript_identifier(variable.name))
                for variable in server.variables
            ),
        )


def _client_name(ir: ClientIr, options: TypeScriptClientOptions) -> str:
    return options.client_name or f"{pascal_case(ir.title)}Client"


def _property(value: str) -> str:
    return value if _VALID_IDENTIFIER.fullmatch(value) else json.dumps(value)


def _route_key(route: RouteDecl | NotificationDecl) -> str:
    return typescript_identifier(route.rpc_name)


def _api_class(path: tuple[str, ...]) -> str:
    return "".join(pascal_case(segment) for segment in path)


def _api_file(node: NamespaceViewNode) -> str:
    return f"namespaces/{typescript_identifier(node.path[0])}.ts"


def _route_model_names(routes: Iterable[RouteDecl]) -> set[str]:
    names: set[str] = set()
    for route in routes:
        if route.params_model is not None and (
            route.params or route.accepts_extra_params
        ):
            names.add(_schema_name(route.params_model))
        names.update(_model_names(route.result))
    return names


def _model_names(expression: TypeExpr) -> set[str]:
    return {_schema_name(name) for name in named_types(expression)}


def _notification_type(ir: ClientIr) -> TypeExpr | None:
    if not ir.notifications:
        return None
    members = tuple(item.payload for item in ir.notifications)
    return members[0] if len(members) == 1 else UnionType(members)


def _stream_connections(streams: Iterable[BinaryStreamDecl]) -> list[str]:
    connections = {_stream_connection(stream) for stream in streams}
    return sorted(connections)


def _value_import(names: Iterable[str], module: str) -> str:
    values = list(names)
    inline = f'import {{ {", ".join(values)} }} from "{module}";'
    if len(inline) <= 80:
        return inline
    body = "\n".join(f"  {name}," for name in values)
    return f'import {{\n{body}\n}} from "{module}";'


def _type_import(names: Iterable[str], module: str) -> str:
    values = sorted(set(names))
    inline = f'import type {{ {", ".join(values)} }} from "{module}";'
    if len(inline) <= 80:
        return inline
    body = "\n".join(f"  {name}," for name in values)
    return f'import type {{\n{body}\n}} from "{module}";'


def _type_export(names: Iterable[str], module: str) -> str:
    return f'export type {{ {", ".join(sorted(set(names)))} }} from "{module}";'


def _union_alias(name: str, values: Iterable[str]) -> str:
    members = [_ts_literal(value) for value in values]
    inline = f"export type {name} = {' | '.join(members)};"
    if len(inline) <= _TS_WIDTH:
        return inline
    return f"export type {name} =\n" + "\n".join(f"  | {m}" for m in members) + ";"


def _schema_array(schemas: Iterable[str]) -> str:
    values = [_ts_literal(value) for value in schemas]
    inline = f"      schemas: [{', '.join(values)}],"
    if len(inline) <= _TS_WIDTH:
        return inline
    body = "".join(f"        {value},\n" for value in values)
    return f"      schemas: [\n{body}      ],"


def _stream_signature(stream: BinaryStreamDecl) -> str:
    return _socket_signature(stream, f"Promise<{_stream_connection(stream)}>")


def _stream_connection(stream: BinaryStreamDecl) -> str:
    if stream.direction == "client-to-server":
        return "BinarySender"
    if stream.direction == "bidirectional":
        return "BinaryChannel"
    return "BinaryReceiver"


def _socket_model(name: str) -> str:
    return f'import("./models.js").{_schema_name(name)}'


def _socket_signature(
    stream: BinaryStreamDecl | SocketDecl,
    returns: str,
    *,
    options_type: str | None = None,
) -> str:
    name = typescript_identifier(stream.operation_name)
    fields = [
        f"readonly {_property(variable.name)}?: {_server_variable_type(variable)}"
        for variable in stream.call_variables
    ]
    if options_type:
        path = f"    options?: {{ {'; '.join(fields)} }},\n" if fields else ""
        return (
            f"  {name}(\n{path}"
            f"    local?: {options_type} & {{ readonly signal?: AbortSignal }},\n"
            f"  ): {returns} {{"
        )
    if not fields:
        return _socket_return_signature(f"  {name}()", returns)
    inline = f"  {name}(options?: {{ {'; '.join(fields)} }}): {returns} {{"
    if len(inline) <= _TS_WIDTH:
        return inline
    body = "".join(f"    {field};\n" for field in fields)
    return _socket_return_signature(f"  {name}(options?: {{\n{body}  }})", returns)


def _socket_return_signature(prefix: str, returns: str) -> str:
    inline = f"{prefix}: {returns} {{"
    if len(inline.rsplit("\n", 1)[-1]) <= _TS_WIDTH:
        return inline
    inner = returns.removeprefix("Promise<").removesuffix(">")
    return f"{prefix}: Promise<\n    {inner}\n  > {{"


def _enum_type_alias(name: str) -> str:
    name = _schema_name(name)
    prefix = f"export type {name} ="
    target = f"(typeof {name})[keyof typeof {name}];"
    inline = f"{prefix} {target}"
    return inline if len(inline) <= _TS_WIDTH else f"{prefix}\n  {target}"


def _schema_name(value: str) -> str:
    name = pascal_case(value)
    if not name:
        raise UnsupportedSchemaError(
            f"Cannot derive a TypeScript class name from {value!r}"
        )
    if name[0].isdigit():
        name = f"_{name}"
    return name


def _type(expression: TypeExpr, model_name: Callable[[str], str] = _schema_name) -> str:
    match expression:
        case PrimitiveType():
            return _PRIMITIVES[expression.primitive]
        case NamedType():
            return model_name(expression.name)
        case LiteralType():
            return json.dumps(expression.value)
        case EnumLiteralType():
            return f"typeof {model_name(expression.enum)}.{expression.member}"
        case ListType(item=UnionType()):
            return f"({_type(expression.item, model_name)})[]"
        case ListType():
            return f"{_type(expression.item, model_name)}[]"
        case MapType():
            return f"Record<string, {_type(expression.value, model_name)}>"
        case UnionType():
            members = dict.fromkeys(_type(m, model_name) for m in expression.members)
            return " | ".join(members)
    raise TypeError(f"Unsupported type: {type(expression).__name__}")


def _stream_endpoint(stream: BinaryStreamDecl, rpc: str) -> str:
    return _socket_endpoint(
        stream,
        f"binaryStreams.{typescript_identifier(stream.name)}",
        rpc,
        function="resolveStreamEndpoint",
    )


def _socket_handle_endpoint(socket: SocketDecl, rpc: str) -> str:
    return _socket_endpoint(
        socket,
        f"sockets.{typescript_identifier(socket.name)}",
        rpc,
        function="resolveSocketEndpoint",
    )


def _socket_endpoint(
    stream: BinaryStreamDecl | SocketDecl, info: str, rpc: str, *, function: str
) -> str:
    indent = " " * 6
    head = [info, f"{rpc}.variables"]
    if not stream.call_variables:
        inline = f"{indent}{function}({', '.join(head)}),"
        if len(inline) <= _TS_WIDTH:
            return inline
        args = "".join(f"{indent}  {arg},\n" for arg in head)
        return f"{indent}{function}(\n{args}{indent}),"
    fields = [
        f"{_property(variable.name)}: options?.{_property(variable.name)},"
        for variable in stream.call_variables
    ]
    hugged = f"{indent}{function}({', '.join(head)}, {{"
    if len(hugged) <= _TS_WIDTH:
        body = "".join(f"{indent}  {field}\n" for field in fields)
        return f"{hugged}\n{body}{indent}}}),"
    args = "".join(f"{indent}  {arg},\n" for arg in head)
    body = "".join(f"{indent}    {field}\n" for field in fields)
    return f"{indent}{function}(\n{args}{indent}  {{\n{body}{indent}  }},\n{indent}),"


def _server_variable_type(variable: ServerVariableDecl) -> str:
    if variable.enum:
        return " | ".join(_ts_literal(value) for value in variable.enum)
    return "string"


def _server_subprotocols(server: ServerDecl) -> str:
    if server.transport is None:
        return "[]"
    return _array(server.transport.subprotocols)


def _array(values: Iterable[object]) -> str:
    return "[" + ", ".join(_ts_literal(value) for value in values) + "]"


def _ts_literal(value: object) -> str:
    if value is None:
        return "undefined"
    if isinstance(value, bool):
        return str(value).lower()
    return json.dumps(value)


def _comment(value: str) -> str:
    return " ".join(value.split()).replace("*/", "* /")


def _is_null(expression: TypeExpr) -> bool:
    return (
        isinstance(expression, PrimitiveType) and expression.primitive is Primitive.NULL
    )


def _is_discriminator(name: str, expression: TypeExpr) -> bool:
    return name == "type" and isinstance(expression, LiteralType | EnumLiteralType)


def _named_errors(ir: ClientIr) -> bool:
    return any(
        error.name is not None
        for route in chain[RouteDecl | NotificationDecl](
            ir.operations, ir.notifications
        )
        for error in route.errors
    )


_PRIMITIVES = {
    Primitive.STRING: "string",
    Primitive.INTEGER: "number",
    Primitive.NUMBER: "number",
    Primitive.BOOLEAN: "boolean",
    Primitive.NULL: "null",
    Primitive.UUID: "string",
    Primitive.DATETIME: "string",
    Primitive.ANY: "unknown",
}

_CONNECT_OPTIONS = (
    "middleware",
    "credentials",
    "retryAttempts",
    "retryAttemptTimeoutMs",
    "heartbeatIntervalMs",
    "heartbeatTimeoutMs",
    "consecutiveTimeoutLimit",
    "eager",
    "notificationQueueSize",
    "requestTimeoutMs",
    "servers",
    "socketFactory",
    "reconnectMaxAttempts",
    "reconnectShouldRetry",
    "reconnectRandom",
    "onStateChange",
    "onOverflow",
)

_VALID_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")

_RESERVED_WORDS = frozenset(
    {
        "break",
        "case",
        "class",
        "const",
        "constructor",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "enum",
        "export",
        "extends",
        "false",
        "finally",
        "for",
        "function",
        "if",
        "import",
        "in",
        "instanceof",
        "new",
        "null",
        "return",
        "super",
        "switch",
        "this",
        "throw",
        "true",
        "try",
        "typeof",
        "var",
        "void",
        "while",
        "with",
        "yield",
    }
)

_RUNTIME_NAMES = frozenset(
    {
        "Problem",
        "ProblemError",
        "ProtocolError",
        "TransportError",
        "WebSocketCredentials",
        "WebSocketCredentialsProvider",
        "RpcClientCore",
        "RpcStream",
        "RpcClientCall",
        "RpcClientCallOutcome",
        "RpcClientMiddleware",
        "RpcResponseValidationError",
        "RpcConnectionState",
        "RpcNotificationOverflowHandler",
        "RpcClientError",
        "RpcConnectError",
        "RpcConnectionLostError",
        "RpcRemoteError",
        "RpcRequestTimeoutError",
        "RpcRequestOptions",
        "RpcRouteInfo",
        "RpcTransport",
        "RpcTransportError",
    }
)
