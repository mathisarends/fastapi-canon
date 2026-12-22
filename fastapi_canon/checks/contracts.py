from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

from .analysis import (
    HTTP_ROUTE_METHODS,
    RPC_METHOD,
    ContractAnalyzer,
    ExceptionFlow,
    UnknownValue,
)
from .source import NamespaceMount, SourceDefinition, SourceIndex
from .syntax import keyword_value

_API_ROUTERS = frozenset(
    {
        "fastapi_canon.Router",
        "fastapi_canon.routing.api_router.Router",
    }
)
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
        return sum(item.code != "CAN003" for item in self.diagnostics)


@dataclass(frozen=True, slots=True)
class RootCause:
    path: str
    line: int
    message: str
    operations: int


@dataclass(frozen=True, slots=True)
class ContractReport:
    operations: tuple[_Operation, ...]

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
            "root_causes": [asdict(item) for item in self.root_causes],
        }


def _error_class(node: ast.Call) -> ast.expr | None:
    if node.args or keyword_value(node, "exception") is not None:
        return None
    return keyword_value(node, "error")


class CheckContracts:
    def __init__(self, source: SourceIndex) -> None:
        self.source = source
        self._catalog_cache: dict[str, str] | None = None
        self._analyzer = ContractAnalyzer(source)

    def __call__(self) -> ContractReport:
        operations: list[_CheckOperation] = []
        nested = {id(function.node) for function in self.source.nested}
        for function in [*self.source.iter_definitions(), *self.source.nested]:
            if not isinstance(
                function.node, ast.FunctionDef | ast.AsyncFunctionDef
            ) or self.source.referenced(function.module):
                continue
            for decorator in function.node.decorator_list:
                match decorator:
                    case ast.Call(func=ast.Attribute(attr=method, value=owner)):
                        pass
                    case ast.Attribute(attr=method, value=owner):
                        pass
                    case _:
                        continue
                if method == RPC_METHOD:
                    rpc = self._rpc_method(function, decorator, owner, nested=nested)
                    if rpc is not None:
                        operations.append(rpc)
                    continue
                if (
                    not isinstance(decorator, ast.Call)
                    or method not in HTTP_ROUTE_METHODS
                ):
                    continue
                module, router = self.source.value(owner, function.module)
                transport = (
                    "sse" if self._event_stream(decorator, function.module) else "http"
                )
                operation = _CheckOperation(
                    function.name,
                    str(self.source.paths[function.module]),
                    decorator.lineno,
                    transport=transport,
                )
                if id(function.node) in nested:
                    operations.append(operation)
                    self._unknown(
                        operation,
                        "nested route declarations require runtime factory execution",
                    )
                    continue
                constructor = (
                    self.source.resolve(router.func, module)
                    if isinstance(router, ast.Call)
                    else None
                )
                if constructor not in _API_ROUTERS:
                    if constructor in {
                        "fastapi.APIRouter",
                        "fastapi.routing.APIRouter",
                        "fastapi.FastAPI",
                    }:
                        continue
                    operations.append(operation)
                    self._unknown(
                        operation, "unresolved or unsupported router declaration"
                    )
                    continue
                assert isinstance(router, ast.Call)
                operations.append(operation)
                self.source.reset_usage({function.module, module})
                ancestors = self._router_ancestors(router, operation)
                self._operation(
                    operation,
                    function,
                    decorator,
                    layers=[*ancestors, (module, router)],
                )
        return ContractReport(tuple(operation.snapshot() for operation in operations))

    def _event_stream(self, decorator: ast.Call, module: str) -> bool:
        response_class = keyword_value(decorator, "response_class")
        return (
            response_class is not None
            and self.source.resolve(response_class, module) in _EVENT_STREAM_RESPONSES
        )

    def _rpc_method(
        self,
        function: SourceDefinition,
        decorator: ast.expr,
        owner: ast.expr,
        *,
        nested: set[int],
    ) -> _CheckOperation | None:
        self.source.reset_usage({function.module})
        contract = self.source.websocket_contract(owner, function.module)
        if contract is None:
            return None
        declaration, namespaces = contract
        self.source.record_usage(frozenset({namespaces[-1][0]}))
        operation = _CheckOperation(
            function.name,
            str(self.source.paths[function.module]),
            decorator.lineno,
            transport="rpc",
        )
        if id(function.node) in nested:
            self._unknown(
                operation, "nested RPC declarations require runtime factory execution"
            )
            return operation
        if declaration == "incomplete":
            self._unknown(
                operation,
                "WebSocket namespace subclass contracts require runtime class or constructor execution",
            )
            return operation
        call = decorator if isinstance(decorator, ast.Call) else None
        self._operation(
            operation,
            function,
            call,
            layers=namespaces,
            inherited=self._socket_errors(namespaces, operation),
        )
        return operation

    def _socket_errors(
        self, namespaces: Sequence[tuple[str, ast.Call]], operation: _CheckOperation
    ) -> dict[str, str]:
        module, root = namespaces[0]
        if self.source.endpoint(root, module):
            return {}
        for mount in self.source.unresolved_namespaces:
            if self._mounted_errors(mount, operation):
                operation.report(
                    _Diagnostic(
                        "CAN003",
                        "included namespaces could not be resolved; list module-level "
                        "namespaces",
                        str(self.source.paths[mount.module]),
                        mount.line,
                    )
                )
        return self._inherited_errors(namespaces, operation)

    def _mounted_errors(
        self,
        mount: NamespaceMount,
        operation: _CheckOperation,
        *,
        seen: frozenset[NamespaceMount] = frozenset(),
    ) -> dict[str, str]:
        touched = self.source.touched
        contract = self.source.websocket_contract(mount.parent, mount.module)
        layers = contract[1] if contract is not None else []
        errors = self._inherited_errors(layers, operation, seen=seen)
        for scope, layer in layers:
            self._expanded(layer, operation)
            errors.update(
                self._errors(keyword_value(layer, "raises"), scope, operation)
            )
        if not errors:
            self.source.reset_usage(set(touched))
        return errors

    def _inherited_errors(
        self,
        namespaces: Sequence[tuple[str, ast.Call]],
        operation: _CheckOperation,
        *,
        seen: frozenset[NamespaceMount] = frozenset(),
    ) -> dict[str, str]:
        inherited = [
            self._mounted_errors(mount, operation, seen=seen | {mount})
            for mount in self.source.namespace_mounts(
                [declaration for _, declaration in namespaces]
            )
            if mount not in seen
        ]
        if not inherited:
            return {}
        first, *others = inherited
        return {
            exception: error
            for exception, error in first.items()
            if all(exception in errors for errors in others)
        }

    def _operation(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.Call | None,
        *,
        layers: Sequence[tuple[str, ast.Call]],
        inherited: Mapping[str, str] = MappingProxyType({}),
    ) -> None:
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
        if decorator is not None:
            declared.update(
                self._errors(
                    keyword_value(decorator, "raises"), function.module, operation
                )
            )
        gate_flow = ExceptionFlow()
        declarations = [] if operation.transport == "rpc" else list(layers)
        if decorator is not None:
            declarations.append((function.module, decorator))
        for scope, layer in declarations:
            requirement = keyword_value(layer, "requires")
            if requirement is not None:
                gate_flow.extend(
                    self._gates(requirement, scope, operation, declared=declared)
                )
        catalog.update(declared)
        contracts_known = not operation.diagnostics
        flow = self._analyzer.function(
            function,
            iterated=operation.transport == "sse",
            dependency_transport=operation.transport,
        )
        flow.extend(gate_flow)
        flow.extend(self._dependencies(function, transport=operation.transport))
        for scope, layer in declarations:
            flow.extend(self._router_dependencies(layer, scope, operation))
        contracts_known = contracts_known and not any(
            self.source.uncertainties(scope) for scope in self.source.touched
        )
        self._compare(
            operation, flow, catalog, declared=declared, contracts_known=contracts_known
        )
        for scope in sorted(self.source.touched):
            for message in dict.fromkeys(self.source.uncertainties(scope)):
                operation.report(
                    _Diagnostic("CAN003", message, str(self.source.paths[scope]), 1)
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
        contracts_known: bool,
    ) -> None:
        seen: set[_Finding] = set()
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
            if not contracts_known:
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
            key = _Finding(code, escape.exception)
            if key in seen:
                continue
            seen.add(key)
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
    roots: list[Path], references: Sequence[Path] = ()
) -> ContractReport:
    return CheckContracts(SourceIndex.read(roots, references))()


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

    def report(self, diagnostic: _Diagnostic) -> None:
        self._diagnostics.append(diagnostic)

    def snapshot(self) -> _Operation:
        return _Operation(
            self.function, self.path, self.line, self.diagnostics, self.transport
        )
