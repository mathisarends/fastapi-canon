from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from itertools import chain
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

from .analysis import (
    MCP_OPERATIONS,
    MESSAGE_STREAM,
    WEBSOCKET_METHOD,
    WEBSOCKET_OPERATIONS,
    ContractAnalyzer,
    ExceptionFlow,
    UnknownValue,
)
from .declarations import Dependency, SymbolValue
from .memory import Memory
from .scan import retained_result
from .source import (
    ERROR_CATEGORIES,
    ERROR_DECLARATIONS,
    CallRegistration,
    SourceDefinition,
    SourceIndex,
)
from .syntax import (
    HTTP_ROUTE_METHODS,
    is_docstring,
    keyword_value,
    parameter_defaults,
    parsed_annotation,
    subscript_items,
)

_API_ROUTERS = frozenset(
    {
        "fastapi_canon.Router",
        "fastapi_canon.routing.api_router.Router",
    }
)
_FASTAPI_ROUTERS = frozenset(
    {
        "fastapi.APIRouter",
        "fastapi.routing.APIRouter",
        "fastapi.FastAPI",
    }
)
_MCP_ROUTES = frozenset(
    {
        "fastapi_canon.integrations.mcp.McpRoutes",
        "fastapi_canon.routing.McpRoutes",
        "fastapi_canon.routing.mcp_routes.McpRoutes",
    }
)
_MCP_EXCEPTIONS = ("fastmcp.exceptions.FastMCPError", "mcp.MCPError")
_SOCKET_OPERATIONS = frozenset(
    {
        "fastapi_canon.websockets.WebSocketRoutes",
        "fastapi_canon.websockets.operations.WebSocketRoutes",
    }
)
_HANDLER_OWNERS = {
    WEBSOCKET_METHOD: _SOCKET_OPERATIONS,
    MESSAGE_STREAM: _SOCKET_OPERATIONS | _API_ROUTERS,
    "socket": _API_ROUTERS,
    "webrtc": _API_ROUTERS,
    "tool": _MCP_ROUTES,
    "resource": _MCP_ROUTES,
    "prompt": _MCP_ROUTES,
}
_GAPS = frozenset({"CAN001", "CAN002"})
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

    @property
    def unused(self) -> int:
        return sum(item.code == "CAN004" for item in self.diagnostics)


@dataclass(frozen=True, slots=True)
class Review:
    operation: str | None
    error: str
    through: str
    reason: str

    def accepts(self, operation: str, error: str, trace: Sequence[str]) -> bool:
        return (
            self.operation in {None, operation}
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
    worker_only: bool = False

    @property
    def gaps(self) -> int:
        return sum(operation.gaps for operation in self.operations)

    @property
    def unused(self) -> int:
        return sum(operation.unused for operation in self.operations)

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


def _unsettled(review: Review, incomplete: set[str]) -> bool:
    if review.operation is None:
        return bool(incomplete)
    return review.operation in incomplete


def _common_errors(declared: Sequence[Mapping[str, str]]) -> dict[str, str]:
    if not declared:
        return {}
    first, *others = declared
    return {
        exception: error
        for exception, error in first.items()
        if all(exception in errors for errors in others)
    }


def _declared(node: ast.Call, name: str) -> ast.expr | None:
    value = keyword_value(node, name)
    if isinstance(value, ast.Constant) and value.value is None:
        return None
    return value


def _route(node: ast.expr) -> ast.Call | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in HTTP_ROUTE_METHODS
    ):
        return node
    return None


def _handler_transport(attribute: str) -> str:
    if attribute == "webrtc":
        return "webrtc"
    return "mcp" if _HANDLER_OWNERS[attribute] is _MCP_ROUTES else "websocket"


def _router_operations(owners: frozenset[str]) -> str | None:
    if owners >= _SOCKET_OPERATIONS:
        return WEBSOCKET_OPERATIONS
    if owners is _MCP_ROUTES:
        return MCP_OPERATIONS
    return None


def _error_classes(node: ast.Call, constructor: str) -> list[ast.expr]:
    error = keyword_value(node, "error")
    if constructor in ERROR_CATEGORIES and node.args and error is None:
        return node.args
    if node.args or keyword_value(node, "exception") is not None or error is None:
        return []
    return [error]


@dataclass(frozen=True, slots=True)
class _Declaration:
    function: SourceDefinition
    expression: ast.expr
    module: str

    @property
    def call(self) -> ast.Call | None:
        return self.expression if isinstance(self.expression, ast.Call) else None

    @property
    def target(self) -> ast.expr:
        return self.call.func if self.call is not None else self.expression


class CheckContracts:
    def __init__(self, source: SourceIndex, *, reviewed: Sequence[Review] = ()) -> None:
        self.source = source
        self._catalog_cache: dict[str, str] | None = None
        self._routes_cache: dict[str, list[tuple[str, ast.Call]]] | None = None
        self._reviews = tuple(dict.fromkeys(reviewed))
        watched: dict[str, set[str]] = {}
        for review in self._reviews:
            watched.setdefault(review.error, set()).add(review.through)
        self._analyzer = ContractAnalyzer(source, watched=watched)
        self._accepted: dict[Review, dict[str, None]] = {}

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
        for registration in self.source.call_registrations:
            operation = self._registered_operation(registration)
            if operation is not None:
                operations.append(operation)
        incomplete = {item.function for item in operations if not item.complete}
        reviewed: list[Review] = []
        for item in self._reviews:
            covered = self._accepted.get(item, ())
            reviewed.extend(replace(item, operation=name) for name in covered)
        unmatched = [item for item in self._reviews if item not in self._accepted]
        return ContractReport(
            tuple(operation.snapshot() for operation in operations),
            tuple(reviewed),
            tuple(item for item in unmatched if not _unsettled(item, incomplete)),
            tuple(item for item in unmatched if _unsettled(item, incomplete)),
            worker_only=not operations and self.source.declares_worker(),
        )

    def _registered_operation(
        self, registration: CallRegistration
    ) -> _CheckOperation | None:
        module, declaration, handler, enclosing = registration
        target = declaration.func if isinstance(declaration, ast.Call) else declaration
        transport = self._registered_transport(registration, target)
        if transport is None:
            return None
        subject = target.value if isinstance(target, ast.Attribute) else target
        self.source.reset_usage({module})
        name = self.source.resolve(handler, module) if handler is not None else None
        function = self.source.definition(name or "")
        label = (
            name
            if function is not None and name
            else ast.unparse(handler if handler is not None else declaration)
        )
        operation = _CheckOperation(
            label,
            str(self.source.paths[module]),
            declaration.lineno,
            transport=transport,
        )
        if enclosing is not None:
            self._unknown(
                operation,
                "nested handler declarations require runtime factory execution",
            )
        elif function is None or not isinstance(
            function.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            self._unknown(
                operation, "unresolved handler; pass a function from the roots"
            )
        else:
            self.source.record_usage(frozenset({function.module}))
            if not self._registered_contract(
                operation, _Declaration(function, declaration, module)
            ):
                self._unknown(
                    operation,
                    f"unresolved or unsupported declaration of {ast.unparse(subject)}",
                )
        return operation

    def _registered_transport(  # noqa: PLR0911 -- one branch per route kind
        self, registration: CallRegistration, target: ast.expr
    ) -> str | None:
        module, declaration, handler, enclosing = registration
        if not isinstance(target, ast.Attribute):
            return None
        subject = target.value
        if target.attr in _HANDLER_OWNERS:
            owners = _HANDLER_OWNERS[target.attr]
            transport = _handler_transport(target.attr)
        elif isinstance(declaration, ast.Call) and (
            target.attr in HTTP_ROUTE_METHODS or target.attr == "add_api_route"
        ):
            owners = _API_ROUTERS
            module, subject, transport = self.source.route_owner(subject, module)
        else:
            return None
        attribute = _router_operations(owners)
        scope, owner = self.source.value(subject, module)
        if enclosing is None and self._operations_router(owner, scope, attribute):
            return transport
        order = self._owner_classes(subject, module, enclosing, owners=owners)
        if order is not None:
            return transport if owners.intersection(order) else None
        if enclosing is None and target.attr == "add_api_route":
            return transport
        for location, argument in self.source.helper_arguments(enclosing, subject):
            if self._operations_router(argument, location, attribute) is not None:
                return transport
            if (
                _API_ROUTERS.intersection(owners)
                and self.source.receiver(argument, location, None) in _API_ROUTERS
            ):
                return transport
        named = (
            attribute is not None
            and isinstance(target.value, ast.Attribute)
            and target.value.attr == attribute
        )
        known = handler is not None and self.source.definition(
            self.source.resolve(handler, module) or ""
        )
        return transport if named and known else None

    def _registered_contract(
        self, operation: _CheckOperation, declaration: _Declaration
    ) -> bool:
        target = declaration.target
        if not isinstance(target, ast.Attribute):
            return False
        if target.attr in _HANDLER_OWNERS:
            return self._handler_contract(operation, declaration)
        module, subject, _ = self.source.route_owner(target.value, declaration.module)
        scope, router = self.source.value(subject, module)
        if (
            not isinstance(router, ast.Call)
            or self.source.resolve(router.func, scope) not in _API_ROUTERS
        ):
            return False
        self._route_contract(operation, declaration, router=(scope, router))
        return True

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
        return None

    def _route(
        self,
        function: SourceDefinition,
        decorator: ast.Call,
        owner: ast.expr,
        *,
        nested: bool,
    ) -> _CheckOperation | None:
        module, subject, transport = self.source.route_owner(owner, function.module)
        module, router = self.source.value(subject, module)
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
        self.source.reset_usage({function.module})
        self._route_contract(
            operation,
            _Declaration(function, decorator, function.module),
            router=(module, router),
        )
        return operation

    def _route_contract(
        self,
        operation: _CheckOperation,
        declaration: _Declaration,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        self.source.record_usage(frozenset({router[0]}))
        layers = [*self._router_ancestors(router[1], operation), router]
        self._operation(
            operation,
            declaration.function,
            declaration.call,
            layers=layers,
            admission=layers,
            module=declaration.module,
            iterated=operation.transport == "sse",
        )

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
        operation = self._new_operation(
            function, decorator, _handler_transport(target.attr)
        )
        if not nested and self._handler_contract(
            operation, _Declaration(function, decorator, function.module)
        ):
            return operation
        if self._foreign(target, function, owners):
            return None
        reason = (
            "nested handler declarations require runtime factory execution"
            if nested
            else f"unresolved or unsupported declaration of {ast.unparse(target.value)}"
        )
        self._unknown(operation, reason)
        return operation

    def _handler_contract(
        self,
        operation: _CheckOperation,
        declaration: _Declaration,
    ) -> bool:
        target = declaration.target
        if not isinstance(target, ast.Attribute):
            return False
        owners = _HANDLER_OWNERS[target.attr]
        scope, owner = self.source.value(target.value, declaration.module)
        router = self._operations_router(owner, scope, _router_operations(owners))
        if router is not None:
            self.source.record_usage(frozenset({scope, router[0]}))
            contract = (
                self._mcp_operation
                if owners is _MCP_ROUTES
                else self._websocket_operation
            )
            contract(operation, declaration, router=router)
            return True
        if (
            owners is not _MCP_ROUTES
            and isinstance(owner, ast.Call)
            and self.source.resolve(owner.func, scope) in owners
        ):
            self.source.record_usage(frozenset({scope}))
            self._websocket_route(operation, declaration, router=(scope, owner))
            return True
        return False

    def _foreign(
        self, target: ast.Attribute, function: SourceDefinition, owners: frozenset[str]
    ) -> bool:
        name = self.source.resolve(target, function.module)
        definition = self.source.definition(name or "")
        if definition is not None and definition.owner is None:
            return True
        order = self._owner_classes(
            target.value, function.module, function.enclosing, owners=owners
        )
        return order is not None and not owners.intersection(order)

    def _owner_classes(
        self,
        subject: ast.expr,
        module: str,
        enclosing: ast.AST | None,
        *,
        owners: frozenset[str],
    ) -> tuple[str, ...] | None:
        attribute = _router_operations(owners)
        if isinstance(subject, ast.Attribute) and subject.attr == attribute:
            receiver = self.source.receiver(subject.value, module, enclosing)
            order = self.source.mro(receiver) if receiver else None
            if order is None:
                return None
            return tuple(owners) if _API_ROUTERS.intersection(order) else ()
        receiver = self.source.receiver(subject, module, enclosing)
        return self.source.mro(receiver) if receiver else None

    def _websocket_route(
        self,
        operation: _CheckOperation,
        declaration: _Declaration,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        ancestors = self._router_ancestors(router[1], operation)
        admission = [*ancestors, router]
        layers = admission if operation.transport == "webrtc" else [router]
        self._operation(
            operation,
            declaration.function,
            declaration.call,
            layers=layers,
            module=declaration.module,
            admission=admission,
            handshake=operation.transport != "webrtc",
            iterated=True,
        )

    def _mcp_operation(
        self,
        operation: _CheckOperation,
        declaration: _Declaration,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        routers = [*self._router_ancestors(router[1], operation), router]
        self._operation(
            operation,
            declaration.function,
            declaration.call,
            layers=routers,
            module=declaration.module,
            admission=routers,
            inherited=self._route_errors(operation, declaration.function),
            iterated=True,
        )

    def _route_errors(
        self, operation: _CheckOperation, function: SourceDefinition
    ) -> dict[str, str]:
        routes = [
            (function.module, route)
            for route in map(_route, function.node.decorator_list)
            if route is not None
        ]
        registered = self._registered_routes().get(function.name, ())
        self.source.record_usage(frozenset(module for module, _ in registered))
        errors: dict[str, str] = {}
        for module, route in (*routes, *registered):
            self._expanded(route, operation)
            raises = keyword_value(route, "raises")
            errors.update(self._errors(raises, module, operation))
        return errors

    def _registered_routes(self) -> dict[str, list[tuple[str, ast.Call]]]:
        if self._routes_cache is not None:
            return self._routes_cache
        touched = set(self.source.touched)
        routes: dict[str, list[tuple[str, ast.Call]]] = {}
        for module, declaration, handler, enclosing in self.source.call_registrations:
            route = _route(declaration)
            if route is None or handler is None or enclosing is not None:
                continue
            function = self.source.definition(
                self.source.resolve(handler, module) or ""
            )
            if function is not None:
                routes.setdefault(function.name, []).append((module, route))
        self.source.reset_usage(touched)
        self._routes_cache = routes
        return routes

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
        declaration: _Declaration,
        *,
        router: tuple[str, ast.Call],
    ) -> None:
        call, target = declaration.call, declaration.target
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
                declaration.function,
                call,
                layers=routers,
                module=declaration.module,
                admission=routers,
                inherited=self._shared_errors(operation),
                iterated=iterated,
            )
            return
        scope, connected = routers[owner]
        socket = self._socket(_declared(connected, "websocket"), scope, operation)
        self._operation(
            operation,
            declaration.function,
            call,
            layers=[*socket, *routers],
            module=declaration.module,
            admission=routers[owner + 1 :],
            connection=[*routers[: owner + 1], *socket],
            iterated=iterated,
        )

    def _shared_errors(self, operation: _CheckOperation) -> dict[str, str]:
        declared: list[dict[str, str]] = []
        for shared in self.source.compositions:
            touched = self.source.touched
            self._expanded(shared.call, operation)
            value = _declared(shared.call, "websocket")
            socket = self._socket(value, shared.module, operation)
            errors: dict[str, str] = {}
            for scope, layer in socket:
                errors = self._errors(keyword_value(layer, "raises"), scope, operation)
            if errors:
                self.source.record_usage(frozenset({shared.module}))
            else:
                self.source.reset_usage(set(touched))
            declared.append(errors)
        return _common_errors(declared)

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

    def _operation(  # noqa: C901, PLR0912 -- one branch per route kind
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
        defaults = self._default_gates(operation, connection or declarations)
        gated = {} if connection else _common_errors([errors for _, errors in defaults])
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
        for part, known in ((flow, declared), (gate_flow, admitted)):
            self._compare(
                operation,
                part,
                catalog,
                declared=known,
                reported=reported if contracts_known else None,
            )
        for default_flow, errors in defaults:
            known = {**admitted, **errors}
            self._compare(
                operation,
                default_flow,
                {**catalog, **known},
                declared=known,
                reported=reported if contracts_known else None,
            )
            gate_flow.extend(default_flow)
            accepted.update(errors)
        flow.extend(gate_flow)
        for scope in sorted(self.source.touched):
            for message, line in dict.fromkeys(self.source.uncertainties(scope)):
                operation.report(
                    _Diagnostic("CAN003", message, str(self.source.paths[scope]), line)
                )
        if operation.complete:
            self._unused(operation, flow, own=own, gated={**accepted, **gated})

    def _unused(
        self,
        operation: _CheckOperation,
        flow: ExceptionFlow,
        *,
        own: Mapping[str, str],
        gated: Mapping[str, str],
    ) -> None:
        candidates = {
            exception: error
            for exception, error in own.items()
            if exception in self.source.definitions and error not in gated.values()
        }
        unused = self._unraised(candidates, flow)
        if unused:
            touched = set(self.source.touched)
            unused = self._unraised(unused, self._analyzer.providers())
            self.source.reset_usage(touched)
        for error in unused.values():
            operation.report(
                _Diagnostic(
                    "CAN004",
                    f"{error} is declared but no analyzed path raises it",
                    operation.path,
                    operation.line,
                )
            )

    def _default_gates(
        self,
        operation: _CheckOperation,
        layers: Sequence[tuple[str, ast.Call]],
    ) -> list[tuple[ExceptionFlow, dict[str, str]]]:
        if any(self._declares_gate(call, scope) for scope, call in layers):
            return []
        gates: list[tuple[ExceptionFlow, dict[str, str]]] = []
        for composition in self.source.compositions_of(call for _, call in layers):
            flow = ExceptionFlow()
            errors: dict[str, str] = {}
            requirement = keyword_value(composition.call, "requires")
            if requirement is None:
                self._expanded(composition.call, operation)
            else:
                flow = self._gates(
                    requirement, composition.module, operation, declared=errors
                )
            gates.append((flow, errors))
        return gates

    def _declares_gate(self, call: ast.Call, module: str) -> bool:
        requirement = _declared(call, "requires")
        if requirement is None:
            return False
        _, value = self.source.value(requirement, module)
        return not isinstance(value, ast.List | ast.Tuple) or bool(value.elts)

    def _unraised(
        self, declared: Mapping[str, str], flow: ExceptionFlow
    ) -> dict[str, str]:
        escaping = {
            escape.exception
            for escape in flow.escapes
            if escape.exception in self.source.definitions
        }
        raised = set(
            chain.from_iterable(self.source.mro(name) or (name,) for name in escaping)
        )
        return {
            exception: error
            for exception, error in declared.items()
            if exception not in raised
            and escaping.isdisjoint(self.source.mro(exception) or ())
        }

    def _router_ancestors(
        self, router: ast.Call, operation: _CheckOperation
    ) -> list[tuple[str, ast.Call]]:
        ancestors, unresolved = self.source.router_ancestors(router)
        for site in unresolved:
            operation.report(
                _Diagnostic(
                    "CAN003",
                    f"router contracts inherited through {site.form} are outside "
                    "source-declaration analysis",
                    str(self.source.paths[site.module]),
                    site.line,
                )
            )
        return ancestors

    def _expanded(self, call: ast.Call, operation: _CheckOperation) -> None:
        if any(item.arg is None for item in call.keywords):
            self._unknown(
                operation, "expanded keyword arguments may change the contract"
            )

    def _catalog(self) -> dict[str, str]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        touched = set(self.source.touched)
        catalog: dict[str, str] = {}
        for module, node in self.source.error_declarations:
            scope, sequence = self.source.value(node, module)
            if not isinstance(sequence, ast.List | ast.Tuple):
                continue
            for element in sequence.elts:
                catalog.update(self._mapped_errors(element, scope))
        self.source.reset_usage(touched)
        self._catalog_cache = catalog
        return catalog

    def _mapped_errors(self, element: ast.expr, module: str) -> dict[str, str]:
        identity = self.source.resolve(element, module)
        scope, definition = self.source.value(element, module)
        if (
            identity is None
            or not isinstance(definition, ast.Call)
            or (constructor := self.source.resolve(definition.func, scope))
            not in ERROR_DECLARATIONS
        ):
            return {}
        return {
            name: identity
            for node in _error_classes(definition, constructor)
            if (name := self.source.resolve(node, scope))
            and self.source.exception(name)
        }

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
            parts = (
                [(scope, value.left), (scope, value.right)]
                if isinstance(value, ast.BinOp)
                and isinstance(value.op, ast.BitAnd | ast.BitOr)
                else self._sequence(value, scope, operation)
            )
            for owner, element in parts:
                flow.extend(
                    self._gates(element, owner, operation, declared=declared, seen=seen)
                )
            return flow
        if self.source.resolve(value, scope) == "fastapi_canon.public":
            return flow
        predicate = self._gate_predicate(value, scope)
        gate = self._gate_decorator(predicate) if predicate is not None else None
        if predicate is None or gate is None:
            self._unknown(operation, f"unresolved gate: {ast.unparse(node)}")
            return flow
        if isinstance(gate, ast.Call):
            self._gate_error(
                gate, predicate.module, operation=operation, declared=declared
            )
            declared.update(
                self._errors(keyword_value(gate, "raises"), predicate.module, operation)
            )
            parent = keyword_value(gate, "requires")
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
            self._analyzer.function(predicate, dependency_transport=operation.transport)
        )
        flow.extend(self._dependencies(predicate, transport=operation.transport))
        return flow

    def _gate_predicate(self, value: ast.expr, module: str) -> SourceDefinition | None:
        target = value.func if isinstance(value, ast.Call) else value
        definition = self.source.definition(self.source.resolve(target, module) or "")
        if definition is None or not isinstance(value, ast.Call):
            return definition
        decorator = self._gate_decorator(definition)
        if (
            isinstance(decorator, ast.Call)
            and self.source.resolve(decorator.func, definition.module)
            == "fastapi_canon.permission"
        ):
            return definition
        return self._factory_predicate(definition)

    def _factory_predicate(
        self, definition: SourceDefinition
    ) -> SourceDefinition | None:
        factory = definition.node
        if (
            not isinstance(factory, ast.FunctionDef)
            or factory.decorator_list
            or factory.returns is None
        ):
            return None
        annotation = parsed_annotation(factory.returns)
        if (
            annotation is None
            or self.source.resolve(annotation, definition.module)
            != "fastapi_canon.Gate"
        ):
            return None
        body = factory.body[1:] if is_docstring(factory.body[0]) else factory.body
        match body:
            case [
                ast.FunctionDef() | ast.AsyncFunctionDef() as predicate,
                ast.Return(value=ast.Name(id=name)),
            ] if predicate.name == name and len(predicate.decorator_list) == 1:
                parameters = {
                    arg.arg
                    for arg in ast.walk(factory.args)
                    if isinstance(arg, ast.arg)
                }
                if any(
                    isinstance(node, ast.Name) and node.id in parameters
                    for node in ast.walk(predicate.decorator_list[0])
                ):
                    return None
                return self.source.local_definition(predicate)
            case _:
                return None

    def _gate_decorator(self, predicate: SourceDefinition) -> ast.expr | None:
        if not isinstance(predicate.node, ast.FunctionDef | ast.AsyncFunctionDef):
            return None
        for decorator in predicate.node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            kind = self.source.resolve(target, predicate.module)
            if kind in {
                "fastapi_canon.gate",
                "fastapi_canon.authenticated",
                "fastapi_canon.permission",
            }:
                return decorator
        return None

    def _gate_error(
        self,
        call: ast.Call,
        module: str,
        *,
        operation: _CheckOperation,
        declared: dict[str, str],
    ) -> None:
        if any(item.arg is None for item in call.keywords):
            self._unknown(operation, "expanded keyword arguments may change the gate")
        error = keyword_value(call, "denied")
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
                or (constructor := self.source.resolve(definition.func, scope))
                not in ERROR_DECLARATIONS
            ):
                self._unknown(
                    operation, f"unresolved Error definition: {ast.unparse(element)}"
                )
                continue
            if (
                identity is None
                and isinstance(element, ast.Call)
                and constructor in ERROR_CATEGORIES
            ):
                identity = ast.unparse(element)
            nodes = _error_classes(definition, constructor)
            if not nodes:
                self._unknown(
                    operation,
                    (
                        "pass the exception class as error= in the Error for "
                        f"{ast.unparse(element)}"
                    ),
                )
                continue
            for item in nodes:
                exception = self.source.resolve(item, scope)
                if (
                    identity is None
                    or exception is None
                    or not self.source.exception(exception)
                ):
                    self._unknown(
                        operation, f"unresolved Error exception: {ast.unparse(element)}"
                    )
                else:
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
        seen = seen | {function.name}
        for dependency in self._declared_dependencies(function):
            if isinstance(dependency, UnknownValue):
                flow.add_unknown(dependency)
                continue
            called, signatures = self._dependency(
                dependency, function, transport=transport
            )
            flow.extend(called)
            for signature in signatures:
                flow.extend(self._dependencies(signature, seen, transport=transport))
        return flow

    def _declared_dependencies(
        self, function: SourceDefinition
    ) -> Iterator[Dependency | UnknownValue]:
        node = function.node
        assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        defaults = parameter_defaults(node.args)
        for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
            for expression in filter(None, (arg.annotation, defaults.get(arg.arg))):
                parsed = parsed_annotation(expression)
                if parsed is None:
                    yield UnknownValue(
                        "unresolved dependency annotation", function.name, node.lineno
                    )
                    continue
                module, value = self.source.value(parsed, function.module)
                annotated = (
                    (function.module, arg.annotation)
                    if arg.annotation is not None
                    else None
                )
                if expression is arg.annotation and isinstance(value, ast.Subscript):
                    annotated = (module, subscript_items(value)[0])
                for call in ast.walk(value):
                    if (
                        isinstance(call, ast.Call)
                        and self.source.resolve(call.func, module) in _DEPENDENCIES
                    ):
                        target = self._dependency_value(call, module, annotated)
                        yield Dependency(target, call.lineno)

    def _dependency_value(
        self, call: ast.Call, module: str, annotated: tuple[str, ast.expr] | None
    ) -> SymbolValue:
        target = call.args[0] if call.args else keyword_value(call, "dependency")
        if target is None:
            if annotated is None:
                return SymbolValue()
            return SymbolValue(self.source.annotation(annotated[1], annotated[0]) or "")
        value = self.source.infer(target, module, {})
        if self.source.definition(value.name) is not None:
            return value
        if isinstance(target, ast.Attribute) and value.receiver:
            method = self.source.method(value.receiver, target.attr)
            if method is not None:
                return replace(value, name=method.name)
        return SymbolValue(self.source.origin(target, module) or "")

    def _dependency(
        self,
        dependency: Dependency,
        function: SourceDefinition,
        *,
        transport: str | None,
    ) -> tuple[ExceptionFlow, list[SourceDefinition]]:
        value, line = dependency
        definition = self.source.definition(value.name)
        if definition is None and value.name:
            return ExceptionFlow(), []
        receiver = value.receiver
        if definition is not None and isinstance(definition.node, ast.ClassDef):
            if not value.instance:
                return (
                    self._analyzer.construct(definition, function, line=line),
                    self.source.signatures(definition),
                )
            receiver = definition.name
            definition = self.source.method(receiver, "__call__")
        if definition is None or self.source.abstract(definition):
            unknown = UnknownValue("unresolved FastAPI dependency", function.name, line)
            return ExceptionFlow(unknowns=[unknown]), []
        flow = self._analyzer.function(
            definition,
            receiver=receiver if definition.owner else None,
            dependency_transport=transport,
        )
        return flow, [definition]

    def _compare(  # noqa: C901 -- one branch per route kind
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
                    operation.report(
                        _Diagnostic(
                            "CAN003",
                            (
                                "WebSocketException may escape an HTTP operation; "
                                "transport narrowing is unresolved"
                            ),
                            self._origin_path(escape.trace[-1]),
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
                for review in accepted:
                    self._accepted.setdefault(review, {})[operation.function] = None
                continue
            key = _Finding(code, escape.exception)
            if key in reported:
                continue
            reported.add(key)
            message = (
                f"{escape.exception}: {mapped} is missing from raises"
                if mapped
                else (
                    f"{escape.exception}: no Error mapping in raises or the "
                    "application catalog"
                )
            )
            operation.report(
                _Diagnostic(
                    code,
                    message,
                    self._origin_path(escape.trace[-1]),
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

    def _origin_path(self, name: str) -> str:
        origin = self.source.definition(name)
        assert origin is not None
        return str(self.source.paths[origin.module])


def analyze_error_contracts(
    roots: list[Path],
    references: Sequence[Path] = (),
    *,
    reviewed: Sequence[Review] = (),
    external: Sequence[str] = (),
) -> ContractReport:
    source = SourceIndex.read(roots, references, external=external)
    memory = retained_result(
        ("errors", *roots, None, *references),
        (source.packages, tuple(reviewed), frozenset(external)),
        Memory,
    )
    check = CheckContracts(source, reviewed=reviewed)
    if memory is None:
        return check()
    recall = source.recall_from(memory)
    report = check()
    recall.commit()
    return report


class _CauseLocation(NamedTuple):
    path: str
    line: int
    message: str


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
