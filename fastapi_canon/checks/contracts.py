from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import chain
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

from .analysis import (
    HTTP_ROUTE_METHODS,
    MCP_OPERATIONS,
    MESSAGE_STREAM,
    WEBSOCKET_METHOD,
    WEBSOCKET_OPERATIONS,
    ContractAnalyzer,
    ExceptionFlow,
    UnknownValue,
)
from .source import SourceDefinition, SourceIndex, ToolRegistration
from .syntax import keyword_value

_API_ROUTERS = frozenset(
    {
        "fastapi_canon.Router",
        "fastapi_canon.routing.api_router.Router",
    }
)
_FASTAPI_ROUTERS = frozenset(
    {"fastapi.APIRouter", "fastapi.routing.APIRouter", "fastapi.FastAPI"}
)
_MCP_SERVERS = frozenset(
    {
        "fastapi_canon.integrations.mcp.McpServer",
        "fastapi_canon.integrations.mcp.server.McpServer",
    }
)
_MCP_TOOL = "tool"
_MCP_EXCEPTIONS = ("fastmcp.exceptions.FastMCPError", "mcp.MCPError")
_SOCKET_OPERATIONS = frozenset({"fastapi_canon.websockets.operations.WebSocketRoutes"})
_HANDLER_OWNERS = {
    WEBSOCKET_METHOD: _SOCKET_OPERATIONS,
    MESSAGE_STREAM: _SOCKET_OPERATIONS | _API_ROUTERS,
    "socket": _API_ROUTERS,
    _MCP_TOOL: _MCP_SERVERS,
    "resource": _MCP_SERVERS,
    "prompt": _MCP_SERVERS,
}
_WEBRTC_SESSIONS = frozenset(
    {
        "fastapi_canon.integrations.webrtc.webrtc",
        "fastapi_canon.integrations.webrtc.declarations.webrtc",
    }
)
_GAPS = frozenset({"CAN001", "CAN002"})
_EVENT_STREAM_RESPONSES = frozenset({"fastapi.sse.EventSourceResponse"})
_ERROR = "fastapi_canon.Error"
_ERRORS = frozenset(
    {_ERROR, "fastapi_canon.error.Error", "fastapi_canon.error.error.Error"}
)
_DEPENDENCIES = {
    "fastapi.Depends",
    "fastapi.params.Depends",
    "fastapi.Security",
    "fastapi.params.Security",
}


@dataclass(frozen=True, slots=True)
class _Diagnostic:
    code: str
    message: str
    path: str
    line: int
    trace: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Operation:
    function: str
    path: str
    line: int
    diagnostics: tuple[_Diagnostic, ...] = ()
    transport: str = "http"

    @property
    def complete(self) -> bool:
        return not any(item.code == "CAN003" for item in self.diagnostics)

    @property
    def gaps(self) -> int:
        return sum(item.code in _GAPS for item in self.diagnostics)


@dataclass(frozen=True, slots=True)
class Review:
    operation: str
    error: str
    through: str
    reason: str

    def accepts(self, operation: str, error: str, trace: Sequence[str]) -> bool:
        return (
            self.operation == operation
            and self.error == error
            and self.through in trace
        )


@dataclass(frozen=True, slots=True)
class RootCause:
    path: str
    line: int
    message: str
    operations: int


@dataclass(frozen=True, slots=True)
class ContractReport:
    operations: tuple[_Operation, ...]
    reviewed: tuple[Review, ...] = ()
    stale: tuple[Review, ...] = ()
    unverified: tuple[Review, ...] = ()

    @property
    def gaps(self) -> int:
        return sum(operation.gaps for operation in self.operations)

    @property
    def incomplete(self) -> int:
        return sum(not operation.complete for operation in self.operations)

    @property
    def root_causes(self) -> tuple[RootCause, ...]:
        affected: dict[_CauseLocation, set[str]] = {}
        for operation in self.operations:
            for item in operation.diagnostics:
                if item.code == "CAN003":
                    key = _CauseLocation(item.path, item.line, item.message)
                    affected.setdefault(key, set()).add(operation.function)
        causes = (
            RootCause(path, line, message, len(functions))
            for (path, line, message), functions in affected.items()
        )
        return tuple(
            sorted(causes, key=lambda item: (-item.operations, item.path, item.line))
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "operations": [
                {
                    "function": operation.function,
                    "path": operation.path,
                    "line": operation.line,
                    "diagnostics": [asdict(item) for item in operation.diagnostics],
                    "transport": operation.transport,
                    "complete": operation.complete,
                }
                for operation in self.operations
            ],
            "contract_gaps": self.gaps,
            "incomplete_operations": self.incomplete,
            "reviewed": [asdict(item) for item in self.reviewed],
            "stale_reviews": [asdict(item) for item in self.stale],
            "unverified_reviews": [asdict(item) for item in self.unverified],
            "root_causes": [asdict(item) for item in self.root_causes],
        }


def _declared(node: ast.Call, name: str) -> ast.expr | None:
    value = keyword_value(node, name)
    if isinstance(value, ast.Constant) and value.value is None:
        return None
    return value


def _router_operations(owners: frozenset[str]) -> str | None:
    if owners >= _SOCKET_OPERATIONS:
        return WEBSOCKET_OPERATIONS
    if owners is _MCP_SERVERS:
        return MCP_OPERATIONS
    return None


def _error_class(node: ast.Call) -> ast.expr | None:
    if node.args or keyword_value(node, "exception") is not None:
        return None
    return keyword_value(node, "error")


class CheckContracts:
    def __init__(self, source: SourceIndex, *, reviewed: Sequence[Review] = ()) -> None:
        self.source = source
        self._catalog_cache: dict[str, str] | None = None
        self._reviews = tuple(dict.fromkeys(reviewed))
        watched: dict[str, set[str]] = {}
        for review in self._reviews:
            watched.setdefault(review.error, set()).add(review.through)
        self._analyzer = ContractAnalyzer(source, watched=watched)
        self._accepted: set[Review] = set()

    def __call__(self) -> ContractReport:
        operations: list[_CheckOperation] = []
        nested = {id(function.node) for function in self.source.nested}
        for function in [*self.source.iter_definitions(), *self.source.nested]:
            if not isinstance(
                function.node, ast.FunctionDef | ast.AsyncFunctionDef
            ) or self.source.referenced(function.module):
                continue
            for decorator in function.node.decorator_list:
                operation = self._declared_operation(
                    function, decorator, nested=id(function.node) in nested
                )
                if operation is not None:
                    operations.append(operation)
        for registration in self.source.tool_registrations:
            operation = self._registered_tool(registration)
            if operation is not None:
                operations.append(operation)
        incomplete = {item.function for item in operations if not item.complete}
        unmatched = [item for item in self._reviews if item not in self._accepted]
        return ContractReport(
            tuple(operation.snapshot() for operation in operations),
            tuple(item for item in self._reviews if item in self._accepted),
            tuple(item for item in unmatched if item.operation not in incomplete),
            tuple(item for item in unmatched if item.operation in incomplete),
        )

    def _registered_tool(self, tool: ToolRegistration) -> _CheckOperation | None:
        module = tool.module
        self.source.reset_usage({module})
        name = self.source.resolve(tool.handler, module)
        function = self.source.definition(name or "")
        operation = _CheckOperation(
            name if function is not None and name else ast.unparse(tool.handler),
            str(self.source.paths[module]),
            tool.call.lineno,
            transport="mcp",
        )
        scope, server = self.source.value(tool.server, module)
        if (
            tool.enclosing is not None
            or not isinstance(server, ast.Call)
            or self.source.resolve(server.func, scope) not in _MCP_SERVERS
        ):
            receiver = self.source.receiver(tool.server, module, tool.enclosing)
            if not _MCP_SERVERS.intersection(self.source.mro(receiver) or ()):
                return None
            self._unknown(
                operation,
                f"unresolved or unsupported declaration of {ast.unparse(tool.server)}"
                if tool.enclosing is None
                else "nested handler declarations require runtime factory execution",
            )
        elif function is None or not isinstance(
            function.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            self._unknown(operation, "unresolved tool; pass a function from the roots")
        else:
            self.source.record_usage(frozenset({scope, function.module}))
            self._operation(
                operation,
                function,
                tool.call,
                layers=[(scope, server)],
                module=module,
                iterated=True,
            )
        return operation

    def _declared_operation(
        self, function: SourceDefinition, decorator: ast.expr, *, nested: bool
    ) -> _CheckOperation | None:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call is not None else decorator
        if isinstance(target, ast.Attribute):
            if call is not None and target.attr in HTTP_ROUTE_METHODS:
                return self._route(function, call, target.value, nested=nested)
            if target.attr in _HANDLER_OWNERS:
                return self._handler(function, decorator, target, nested=nested)
        if (
            call is not None
            and self.source.resolve(target, function.module) in _WEBRTC_SESSIONS
        ):
            return self._webrtc_session(function, call, nested=nested)
        return None

    def _route(
        self,
        function: SourceDefinition,
        decorator: ast.Call,
        owner: ast.expr,
        *,
        nested: bool,
    ) -> _CheckOperation | None:
        module, router = self.source.value(owner, function.module)
        transport = "sse" if self._event_stream(decorator, function.module) else "http"
        operation = self._new_operation(function, decorator, transport)
        if nested:
            self._unknown(
                operation,
                "nested route declarations require runtime factory execution",
            )
            return operation
        constructor = (
            self.source.resolve(router.func, module)
            if isinstance(router, ast.Call)
            else None
        )
        if constructor not in _API_ROUTERS:
            if constructor in _FASTAPI_ROUTERS:
                return None
            self._unknown(operation, "unresolved or unsupported router declaration")
            return operation
        assert isinstance(router, ast.Call)
        self.source.reset_usage({function.module, module})
        layers = [*self._router_ancestors(router, operation), (module, router)]
        self._operation(
            operation,
            function,
            decorator,
            layers=layers,
            admission=layers,
            iterated=transport == "sse",
        )
        return operation

    def _handler(
        self,
        function: SourceDefinition,
        decorator: ast.expr,
        target: ast.Attribute,
        *,
        nested: bool,
    ) -> _CheckOperation | None:
        self.source.reset_usage({function.module})
        owners = _HANDLER_OWNERS[target.attr]
        mcp = owners is _MCP_SERVERS
        operation = self._new_operation(
            function, decorator, "mcp" if mcp else "websocket"
        )
        if not nested:
            scope, owner = self.source.value(target.value, function.module)
            router = self._operations_router(owner, scope, _router_operations(owners))
            if router is not None:
                self.source.record_usage(frozenset({scope, router[0]}))
                if mcp:
                    self._mcp_operation(operation, function, decorator, router=router)
                else:
                    self._websocket_operation(
                        operation, function, decorator, router=router
                    )
                return operation
            if (
                isinstance(owner, ast.Call)
                and self.source.resolve(owner.func, scope) in owners
            ):
                self.source.record_usage(frozenset({scope}))
                if mcp:
                    self._mcp_handler(
                        operation, function, decorator, server=(scope, owner)
                    )
                else:
                    self._websocket_route(
                        operation, function, decorator, router=(scope, owner)
                    )
                return operation
        if self._foreign(target, function, owners):
            return None
        self._unknown(
            operation,
            "nested handler declarations require runtime factory execution"
            if nested
            else f"unresolved or unsupported declaration of {ast.unparse(target.value)}",
        )
        return operation

    def _foreign(
        self, target: ast.Attribute, function: SourceDefinition, owners: frozenset[str]
    ) -> bool:
        name = self.source.resolve(target, function.module)
        definition = self.source.definition(name or "")
        if definition is not None and definition.owner is None:
            return True
        subject = target.value
        operations = _router_operations(owners)
        if isinstance(subject, ast.Attribute) and subject.attr == operations:
            subject, owners = subject.value, _API_ROUTERS
        receiver = self.source.receiver(subject, function.module, function.enclosing)
        order = self.source.mro(receiver) if receiver else None
        return order is not None and not owners.intersection(order)

    def _websocket_route(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.expr,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        ancestors = self._router_ancestors(router[1], operation)
        self._operation(
            operation,
            function,
            decorator if isinstance(decorator, ast.Call) else None,
            layers=[router],
            admission=[*ancestors, router],
            handshake=True,
            iterated=True,
        )

    def _webrtc_session(
        self, function: SourceDefinition, decorator: ast.Call, *, nested: bool
    ) -> _CheckOperation:
        self.source.reset_usage({function.module})
        operation = self._new_operation(function, decorator, "webrtc")
        if nested:
            self._unknown(
                operation,
                "nested WebRTC declarations require runtime factory execution",
            )
        else:
            self._operation(operation, function, decorator, layers=[], iterated=True)
        return operation

    def _mcp_handler(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.expr,
        *,
        server: tuple[str, ast.Call],
    ) -> None:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call is not None else decorator
        if isinstance(target, ast.Attribute) and target.attr == _MCP_TOOL:
            self._operation(operation, function, call, layers=[server], iterated=True)
        else:
            self._unknown(operation, "MCP resources and prompts cannot declare raises=")

    def _mcp_operation(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.expr,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        routers = [*self._router_ancestors(router[1], operation), router]
        self._operation(
            operation,
            function,
            decorator if isinstance(decorator, ast.Call) else None,
            layers=routers,
            admission=routers,
            iterated=True,
        )

    def _event_stream(self, decorator: ast.Call, module: str) -> bool:
        response_class = keyword_value(decorator, "response_class")
        return (
            response_class is not None
            and self.source.resolve(response_class, module) in _EVENT_STREAM_RESPONSES
        )

    def _operations_router(
        self, owner: ast.expr, module: str, operations: str | None
    ) -> tuple[str, ast.Call] | None:
        module, owner = self.source.aliased(owner, module)
        if not isinstance(owner, ast.Attribute) or owner.attr != operations:
            return None
        scope, router = self.source.value(owner.value, module)
        if (
            isinstance(router, ast.Call)
            and self.source.resolve(router.func, scope) in _API_ROUTERS
        ):
            return scope, router
        return None

    def _websocket_operation(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.expr,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call is not None else decorator
        iterated = isinstance(target, ast.Attribute) and target.attr == MESSAGE_STREAM
        routers = [*self._router_ancestors(router[1], operation), router]
        owner = max(
            (
                index
                for index, (_, layer) in enumerate(routers)
                if _declared(layer, "websocket") is not None
            ),
            default=None,
        )
        if owner is None:
            self._operation(
                operation,
                function,
                call,
                layers=routers,
                admission=routers,
                inherited=self._shared_errors(operation),
                iterated=iterated,
            )
            return
        scope, declaration = routers[owner]
        socket = self._socket(_declared(declaration, "websocket"), scope, operation)
        self._operation(
            operation,
            function,
            call,
            layers=[*socket, *routers],
            admission=routers[owner + 1 :],
            connection=[*routers[: owner + 1], *socket],
            iterated=iterated,
        )

    def _shared_errors(self, operation: _CheckOperation) -> dict[str, str]:
        declared: list[dict[str, str]] = []
        for shared in self.source.shared_sockets:
            touched = self.source.touched
            self._expanded(shared.composition, operation)
            value = _declared(shared.composition, "websocket")
            socket = self._socket(value, shared.module, operation)
            errors: dict[str, str] = {}
            for scope, layer in socket:
                errors = self._errors(keyword_value(layer, "raises"), scope, operation)
            if errors:
                self.source.record_usage(frozenset({shared.module}))
            else:
                self.source.reset_usage(set(touched))
            declared.append(errors)
        if not declared:
            return {}
        first, *others = declared
        return {
            exception: error
            for exception, error in first.items()
            if all(exception in errors for errors in others)
        }

    def _socket(
        self, node: ast.expr | None, module: str, operation: _CheckOperation
    ) -> list[tuple[str, ast.Call]]:
        if node is None:
            return []
        socket = self.source.socket_declaration(node, module)
        if socket is None:
            operation.report(
                _Diagnostic(
                    "CAN003",
                    "websocket= could not be resolved; pass WebSocket(...)",
                    str(self.source.paths[module]),
                    node.lineno,
                )
            )
            return []
        self._expanded(socket[1], operation)
        return [socket]

    def _operation(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.Call | None,
        *,
        layers: Sequence[tuple[str, ast.Call]],
        admission: Sequence[tuple[str, ast.Call]] = (),
        connection: Sequence[tuple[str, ast.Call]] = (),
        inherited: Mapping[str, str] = MappingProxyType({}),
        module: str | None = None,
        handshake: bool = False,
        iterated: bool = False,
    ) -> None:
        if module is None:
            module = function.module
        calls = [layer for _, layer in layers]
        if decorator is not None:
            calls.append(decorator)
        for call in calls:
            self._expanded(call, operation)
        catalog = dict(self._catalog())
        declared = dict(inherited)
        for scope, layer in layers:
            declared.update(
                self._errors(keyword_value(layer, "raises"), scope, operation)
            )
        own: dict[str, str] = {}
        if decorator is not None:
            own = self._errors(keyword_value(decorator, "raises"), module, operation)
            declared.update(own)
        gate_flow = ExceptionFlow()
        accepted: dict[str, str] = {}
        for scope, layer in connection:
            requirement = keyword_value(layer, "requires")
            if requirement is not None:
                gate_flow.extend(
                    self._gates(requirement, scope, operation, declared=accepted)
                )
        declarations = list(admission)
        if decorator is not None:
            declarations.append((module, decorator))
        gated: dict[str, str] = {}
        for scope, layer in declarations:
            requirement = keyword_value(layer, "requires")
            if requirement is not None:
                gate_flow.extend(
                    self._gates(requirement, scope, operation, declared=gated)
                )
        admitted = {**declared, **gated}
        for scope, layer in admission:
            admitted.update(
                self._errors(keyword_value(layer, "raises"), scope, operation)
            )
        if not handshake:
            declared = admitted
        admitted = {**admitted, **accepted}
        catalog.update(admitted)
        contracts_known = not operation.diagnostics
        flow = self._analyzer.function(
            function, iterated=iterated, dependency_transport=operation.transport
        )
        flow.extend(self._dependencies(function, transport=operation.transport))
        for scope, layer in (*connection, *declarations):
            gate_flow.extend(self._router_dependencies(layer, scope, operation))
        contracts_known = contracts_known and not any(
            self.source.uncertainties(scope) for scope in self.source.touched
        )
        reported: set[_Finding] = set()
        for part, accepted in ((flow, declared), (gate_flow, admitted)):
            self._compare(
                operation,
                part,
                catalog,
                declared=accepted,
                reported=reported if contracts_known else None,
            )
        flow.extend(gate_flow)
        for scope in sorted(self.source.touched):
            for message in dict.fromkeys(self.source.uncertainties(scope)):
                operation.report(
                    _Diagnostic("CAN003", message, str(self.source.paths[scope]), 1)
                )
        if operation.complete:
            self._unused(operation, flow, own=own, gated=gated)

    def _unused(
        self,
        operation: _CheckOperation,
        flow: ExceptionFlow,
        *,
        own: Mapping[str, str],
        gated: Mapping[str, str],
    ) -> None:
        definitions = self.source.definitions
        escaping = {escape.exception for escape in flow.escapes}.intersection(
            definitions
        )
        raised = set(
            chain.from_iterable(self.source.mro(name) or (name,) for name in escaping)
        )
        for exception, error in own.items():
            if (
                exception not in definitions
                or exception in raised
                or error in gated.values()
                or escaping.intersection(self.source.mro(exception) or ())
            ):
                continue
            operation.report(
                _Diagnostic(
                    "CAN004",
                    f"{error} is declared but no analyzed path raises it",
                    operation.path,
                    operation.line,
                )
            )

    def _router_ancestors(
        self, router: ast.Call, operation: _CheckOperation
    ) -> list[tuple[str, ast.Call]]:
        ancestors, unresolved = self.source.router_ancestors(router)
        for scope, line in unresolved:
            operation.report(
                _Diagnostic(
                    "CAN003",
                    "router contracts inherited through include_router are outside "
                    "source-declaration analysis",
                    str(self.source.paths[scope]),
                    line,
                )
            )
        return ancestors

    def _expanded(self, call: ast.Call, operation: _CheckOperation) -> None:
        if any(item.arg is None for item in call.keywords):
            self._unknown(
                operation, "expanded keyword arguments may change the contract"
            )

    def _catalog(self) -> dict[str, str]:
        if self._catalog_cache is None:
            touched = set(self.source.touched)
            catalog: dict[str, str] = {}
            for module, node in self.source.error_declarations:
                scope, sequence = self.source.value(node, module)
                if not isinstance(sequence, ast.List | ast.Tuple):
                    continue
                for element in sequence.elts:
                    mapped = self._mapped_error(element, scope)
                    if mapped is not None:
                        catalog[mapped.exception] = mapped.error
            self.source.reset_usage(touched)
            self._catalog_cache = catalog
        return self._catalog_cache

    def _mapped_error(self, element: ast.expr, module: str) -> _ErrorMapping | None:
        identity = self.source.resolve(element, module)
        scope, definition = self.source.value(element, module)
        if (
            identity is None
            or not isinstance(definition, ast.Call)
            or self.source.resolve(definition.func, scope) not in _ERRORS
        ):
            return None
        exception_node = _error_class(definition)
        exception = (
            self.source.resolve(exception_node, scope) if exception_node else None
        )
        if exception is None or not self.source.exception(exception):
            return None
        return _ErrorMapping(exception, identity)

    def _gates(
        self,
        node: ast.expr,
        module: str,
        operation: _CheckOperation,
        *,
        declared: dict[str, str],
        seen: frozenset[int] = frozenset(),
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        scope, value = self.source.value(node, module)
        if id(value) in seen:
            self._unknown(operation, "recursive gate declaration")
            return flow
        seen = seen | {id(value)}
        if isinstance(value, ast.List | ast.Tuple | ast.BinOp):
            for owner, element in self._sequence(value, scope, operation):
                flow.extend(
                    self._gates(element, owner, operation, declared=declared, seen=seen)
                )
            return flow
        name = self.source.resolve(value, scope)
        predicate = self.source.definition(name or "")
        if predicate and isinstance(
            predicate.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            for decorator in predicate.node.decorator_list:
                target = (
                    decorator.func if isinstance(decorator, ast.Call) else decorator
                )
                kind = self.source.resolve(target, predicate.module)
                if kind not in {"fastapi_canon.gate", "fastapi_canon.authenticated"}:
                    continue
                if isinstance(decorator, ast.Call):
                    self._gate_error(
                        decorator,
                        "error" if kind == "fastapi_canon.authenticated" else "denied",
                        predicate.module,
                        operation=operation,
                        declared=declared,
                    )
                    declared.update(
                        self._errors(
                            keyword_value(decorator, "raises"),
                            predicate.module,
                            operation,
                        )
                    )
                    parent = keyword_value(decorator, "requires")
                    if parent is not None:
                        flow.extend(
                            self._gates(
                                parent,
                                predicate.module,
                                operation,
                                declared=declared,
                                seen=seen,
                            )
                        )
                flow.extend(
                    self._analyzer.function(
                        predicate, dependency_transport=operation.transport
                    )
                )
                flow.extend(
                    self._dependencies(predicate, transport=operation.transport)
                )
                return flow
        self._unknown(operation, f"unresolved gate: {ast.unparse(node)}")
        return flow

    def _gate_error(
        self,
        call: ast.Call,
        keyword: str,
        module: str,
        *,
        operation: _CheckOperation,
        declared: dict[str, str],
    ) -> None:
        if any(item.arg is None for item in call.keywords):
            self._unknown(operation, "expanded keyword arguments may change the gate")
        error = keyword_value(call, keyword)
        if error is not None:
            declared.update(
                self._errors(ast.List(elts=[error], ctx=ast.Load()), module, operation)
            )

    def _errors(
        self, node: ast.expr | None, module: str, operation: _CheckOperation
    ) -> dict[str, str]:
        result: dict[str, str] = {}
        for scope, element in self._sequence(node, module, operation):
            identity = self.source.resolve(element, scope)
            scope, definition = self.source.value(element, scope)
            if (
                not isinstance(definition, ast.Call)
                or self.source.resolve(definition.func, scope) not in _ERRORS
            ):
                self._unknown(
                    operation, f"unresolved Error definition: {ast.unparse(element)}"
                )
                continue
            exception_node = _error_class(definition)
            if exception_node is None:
                self._unknown(
                    operation,
                    f"pass the exception class as error= in the Error for {ast.unparse(element)}",
                )
                continue
            exception = self.source.resolve(exception_node, scope)
            if (
                identity is None
                or exception is None
                or not self.source.exception(exception)
            ):
                self._unknown(
                    operation, f"unresolved Error exception: {ast.unparse(element)}"
                )
                continue
            result[exception] = identity
        return result

    def _router_dependencies(
        self, node: ast.Call, module: str, operation: _CheckOperation
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        for scope, dependency in self._sequence(
            keyword_value(node, "dependencies"), module, operation
        ):
            argument = ast.arg(arg="dependency", annotation=dependency)
            function = ast.FunctionDef(
                name="dependencies",
                args=ast.arguments(
                    posonlyargs=[],
                    args=[argument],
                    kwonlyargs=[],
                    kw_defaults=[],
                    defaults=[],
                ),
                body=[],
                decorator_list=[],
                type_params=[],
            )
            function.lineno = operation.line
            flow.extend(
                self._dependencies(
                    SourceDefinition(f"{scope}.dependencies", scope, function),
                    transport=operation.transport,
                )
            )
        return flow

    def _sequence(
        self,
        node: ast.expr | None,
        module: str,
        operation: _CheckOperation,
        *,
        seen: frozenset[int] = frozenset(),
    ) -> list[tuple[str, ast.expr]]:
        if node is None:
            return []
        module, node = self.source.value(node, module)
        if id(node) in seen:
            self._unknown(operation, "recursive contract sequence")
            return []
        seen = seen | {id(node)}
        match node:
            case ast.List() | ast.Tuple() | ast.Set():
                result: list[tuple[str, ast.expr]] = []
                for element in node.elts:
                    if isinstance(element, ast.Starred):
                        result.extend(
                            self._sequence(element.value, module, operation, seen=seen)
                        )
                    else:
                        result.append((module, element))
                return result
            case ast.BinOp(op=ast.Add()):
                return self._sequence(
                    node.left, module, operation, seen=seen
                ) + self._sequence(node.right, module, operation, seen=seen)
        self._unknown(operation, f"unresolved contract sequence: {ast.unparse(node)}")
        return []

    def _new_operation(
        self, function: SourceDefinition, decorator: ast.expr, transport: str
    ) -> _CheckOperation:
        return _CheckOperation(
            function.name,
            str(self.source.paths[function.module]),
            decorator.lineno,
            transport=transport,
        )

    def _unknown(
        self, operation: _CheckOperation, message: str, line: int | None = None
    ) -> None:
        operation.report(
            _Diagnostic(
                "CAN003",
                message,
                operation.path,
                line if line is not None else operation.line,
            )
        )

    def _dependencies(
        self,
        function: SourceDefinition,
        seen: frozenset[str] = frozenset(),
        *,
        transport: str | None = None,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        if function.name in seen:
            flow.add_unknown(
                UnknownValue(
                    "recursive dependency", function.name, function.node.lineno
                )
            )
            return flow
        node = function.node
        assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        values: list[ast.expr] = [arg.annotation for arg in args if arg.annotation]
        values.extend(node.args.defaults)
        values.extend(value for value in node.args.kw_defaults if value is not None)
        for expression in values:
            if isinstance(expression, ast.Constant) and isinstance(
                expression.value, str
            ):
                try:
                    expression = ast.parse(expression.value, mode="eval").body
                except SyntaxError:
                    flow.add_unknown(
                        UnknownValue(
                            "unresolved dependency annotation",
                            function.name,
                            node.lineno,
                        )
                    )
                    continue
            module, expression = self.source.value(expression, function.module)
            for child in ast.walk(expression):
                if (
                    not isinstance(child, ast.Call)
                    or self.source.resolve(child.func, module) not in _DEPENDENCIES
                ):
                    continue
                target = (
                    child.args[0] if child.args else keyword_value(child, "dependency")
                )
                name = self.source.resolve(target, module) if target else None
                dependency = self.source.definition(name or "")
                if dependency and isinstance(
                    dependency.node, ast.FunctionDef | ast.AsyncFunctionDef
                ):
                    flow.extend(
                        self._analyzer.function(
                            dependency, dependency_transport=transport
                        )
                    )
                    flow.extend(
                        self._dependencies(
                            dependency, seen | {function.name}, transport=transport
                        )
                    )
                elif target is not None and self.source.origin(target, module):
                    continue
                else:
                    flow.add_unknown(
                        UnknownValue(
                            "unresolved FastAPI dependency", function.name, child.lineno
                        )
                    )
        return flow

    def _compare(
        self,
        operation: _CheckOperation,
        flow: ExceptionFlow,
        catalog: dict[str, str],
        *,
        declared: dict[str, str],
        reported: set[_Finding] | None,
    ) -> None:
        for escape in flow.escapes:
            if self.source.framework_exception(escape.exception):
                if self.source.websocket_exception(
                    escape.exception
                ) and operation.transport in {"http", "sse"}:
                    origin = self.source.definitions[escape.trace[-1]]
                    operation.report(
                        _Diagnostic(
                            "CAN003",
                            "WebSocketException may escape an HTTP operation; transport narrowing is unresolved",
                            str(self.source.paths[origin.module]),
                            escape.line,
                            escape.trace,
                        )
                    )
                continue
            if escape.exception.startswith("builtins."):
                continue
            if reported is None or (
                operation.transport == "mcp"
                and self.source.library_subclass(escape.exception, _MCP_EXCEPTIONS)
            ):
                continue
            mapped = next(
                (
                    catalog[base]
                    for base in self.source.mro(escape.exception) or []
                    if base in catalog
                ),
                None,
            )
            code = "CAN001" if mapped else "CAN002"
            if mapped and mapped in declared.values():
                continue
            accepted = [
                review
                for review in self._reviews
                if review.accepts(operation.function, escape.exception, escape.trace)
            ]
            if accepted:
                self._accepted.update(accepted)
                continue
            key = _Finding(code, escape.exception)
            if key in reported:
                continue
            reported.add(key)
            message = (
                f"{escape.exception}: {mapped} is missing from raises"
                if mapped
                else f"{escape.exception}: no Error mapping in raises or the application catalog"
            )
            origin = self.source.definitions[escape.trace[-1]]
            operation.report(
                _Diagnostic(
                    code,
                    message,
                    str(self.source.paths[origin.module]),
                    escape.line,
                    escape.trace,
                )
            )
        for unknown in flow.unknowns:
            unknown_origin = self.source.definition(unknown.function)
            path = (
                str(self.source.paths[unknown_origin.module])
                if unknown_origin
                else operation.path
            )
            diagnostic = _Diagnostic(
                "CAN003", unknown.message, path, unknown.line, (unknown.function,)
            )
            if diagnostic not in operation.diagnostics:
                operation.report(diagnostic)


def analyze_error_contracts(
    roots: list[Path],
    references: Sequence[Path] = (),
    *,
    reviewed: Sequence[Review] = (),
) -> ContractReport:
    return CheckContracts(SourceIndex.read(roots, references), reviewed=reviewed)()


class _CauseLocation(NamedTuple):
    path: str
    line: int
    message: str


class _ErrorMapping(NamedTuple):
    exception: str
    error: str


class _Finding(NamedTuple):
    code: str
    exception: str


class _CheckOperation:
    def __init__(
        self, function: str, path: str, line: int, *, transport: str = "http"
    ) -> None:
        self.function = function
        self.path = path
        self.line = line
        self.transport = transport
        self._diagnostics: list[_Diagnostic] = []

    @property
    def diagnostics(self) -> tuple[_Diagnostic, ...]:
        return tuple(self._diagnostics)

    @property
    def complete(self) -> bool:
        return not any(item.code == "CAN003" for item in self._diagnostics)

    def report(self, diagnostic: _Diagnostic) -> None:
        self._diagnostics.append(diagnostic)

    def snapshot(self) -> _Operation:
        return _Operation(
            self.function, self.path, self.line, self.diagnostics, self.transport
        )
