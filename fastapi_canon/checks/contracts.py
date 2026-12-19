from __future__ import annotations

import ast
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NamedTuple

from fastapi_canon.checks.analysis import (
    HTTP_ROUTE_METHODS,
    RPC_METHOD,
    ContractAnalyzer,
    ExceptionFlow,
    UnknownValue,
)
from fastapi_canon.checks.source import SourceDefinition, SourceIndex

_API_ROUTERS = frozenset(
    {
        "fastapi_canon.APIRouter",
        "fastapi_canon.routing.api_router.APIRouter",
    }
)
_CANON_ROUTERS = frozenset({"fastapi_canon.routing.http.CanonRouter", *_API_ROUTERS})
_EVENT_STREAM_RESPONSES = frozenset({"fastapi.sse.EventSourceResponse"})
_ERROR = "fastapi_canon.Error"
_ERRORS = frozenset(
    {_ERROR, "fastapi_canon.error.Error", "fastapi_canon.error.error.Error"}
)
_RPC_BINDINGS = frozenset(
    {
        "fastapi_canon.integrations.websockets.RpcErrorBinding",
        "fastapi_canon.integrations.websockets.errors.RpcErrorBinding",
    }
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
        return sum(
            item.code != "CAN003"
            for operation in self.operations
            for item in operation.diagnostics
        )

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


def _keyword(node: ast.Call, name: str) -> ast.expr | None:
    return next((item.value for item in node.keywords if item.arg == name), None)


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
                if isinstance(decorator, ast.Call) and isinstance(
                    decorator.func, ast.Attribute
                ):
                    method, owner = decorator.func.attr, decorator.func.value
                elif isinstance(decorator, ast.Attribute):
                    method, owner = decorator.attr, decorator.value
                else:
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
                supported = _API_ROUTERS if transport == "sse" else _CANON_ROUTERS
                if constructor not in supported:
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
                self._operation(
                    operation, function, decorator, module=module, router=router
                )
        return ContractReport(tuple(operation.snapshot() for operation in operations))

    def _event_stream(self, decorator: ast.Call, module: str) -> bool:
        response_class = _keyword(decorator, "response_class")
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
        contract = self.source.rpc_channel_contract(owner, function.module)
        if contract is None:
            return None
        declaration, channels = contract
        module, channel = channels[-1]
        declaration_modules = self.source.touched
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
                "RPC channel subclass contracts require runtime class or constructor execution",
            )
            return operation
        call = decorator if isinstance(decorator, ast.Call) else None
        self._operation(
            operation,
            function,
            call,
            module=module,
            router=channel,
            channel_ancestors=channels[:-1],
            declaration_modules=declaration_modules,
        )
        return operation

    def _operation(
        self,
        operation: _CheckOperation,
        function: SourceDefinition,
        decorator: ast.Call | None,
        *,
        module: str,
        router: ast.Call,
        channel_ancestors: Sequence[tuple[str, ast.Call]] = (),
        declaration_modules: frozenset[str] = frozenset(),
    ) -> None:
        self.source.reset_usage({function.module, module, *declaration_modules})
        ancestors, unresolved = self.source.router_ancestors(router)
        layers = []
        for owner, declaration in [*ancestors, *channel_ancestors, (module, router)]:
            policy_node = _keyword(declaration, "policy")
            if policy_node is None or operation.transport == "rpc":
                layers.append((owner, declaration))
                continue
            scope, policy = self.source.value(policy_node, owner)
            if not (isinstance(policy, ast.Constant) and policy.value is None):
                if isinstance(policy, ast.Call) and self.source.resolve(
                    policy.func, scope
                ) in {
                    "fastapi_canon.RouterPolicy",
                    "fastapi_canon.routing.policy.RouterPolicy",
                }:
                    layers.append((scope, policy))
                else:
                    self._unknown(operation, "unresolved RouterPolicy declaration")
            layers.append((owner, declaration))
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
        calls = [layer for _, layer in layers]
        if decorator is not None:
            calls.append(decorator)
        for call in calls:
            if any(item.arg is None for item in call.keywords):
                self._unknown(
                    operation, "expanded keyword arguments may change the contract"
                )
        catalog = dict(self._catalog())
        declared: dict[str, str] = {}
        for scope, layer in layers:
            declared.update(self._errors(_keyword(layer, "raises"), scope, operation))
        if decorator is not None:
            declared.update(
                self._errors(_keyword(decorator, "raises"), function.module, operation)
            )
        gate_flow = ExceptionFlow()
        if operation.transport != "rpc":
            declarations = list(layers)
            if decorator is not None:
                declarations.append((function.module, decorator))
            for scope, layer in declarations:
                requirement = _keyword(layer, "requires")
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
        for scope, layer in layers:
            flow.extend(self._router_dependencies(layer, scope, operation))
        if decorator is not None:
            flow.extend(
                self._router_dependencies(decorator, function.module, operation)
            )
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
        exception_node = (
            definition.args[0] if definition.args else _keyword(definition, "exception")
        )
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
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "permission"
        ):
            owner, receiver = self.source.value(value.func.value, scope)
            if (
                isinstance(receiver, ast.Call)
                and self.source.resolve(receiver.func, owner)
                == "fastapi_canon.authenticated"
            ):
                scope, value = owner, receiver
        if (
            isinstance(value, ast.Call)
            and self.source.resolve(value.func, scope) == "fastapi_canon.authenticated"
        ):
            self._gate_error(
                value, "error", scope, operation=operation, declared=declared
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
                if (
                    self.source.resolve(target, predicate.module)
                    != "fastapi_canon.gate"
                ):
                    continue
                if isinstance(decorator, ast.Call):
                    self._gate_error(
                        decorator,
                        "denied",
                        predicate.module,
                        operation=operation,
                        declared=declared,
                    )
                    parent = _keyword(decorator, "requires")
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
        error = _keyword(call, keyword)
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
            rpc = operation.transport == "rpc"
            if rpc and identity is not None and self.source.rpc_error(identity):
                result[identity] = identity
                continue
            scope, definition = self.source.value(element, scope)
            if (
                rpc
                and isinstance(definition, ast.Call)
                and definition.args
                and self.source.resolve(definition.func, scope) in _RPC_BINDINGS
            ):
                bound = self.source.resolve(definition.args[0], scope)
                if bound is not None and self.source.exception(bound):
                    result[bound] = identity or ast.unparse(element)
                    continue
            if (
                not isinstance(definition, ast.Call)
                or self.source.resolve(definition.func, scope) not in _ERRORS
            ):
                self._unknown(
                    operation, f"unresolved Error definition: {ast.unparse(element)}"
                )
                continue
            exception_node = (
                definition.args[0]
                if definition.args
                else _keyword(definition, "exception")
            )
            exception = (
                self.source.resolve(exception_node, scope) if exception_node else None
            )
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
            _keyword(node, "dependencies"), module, operation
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
        if isinstance(node, ast.List | ast.Tuple | ast.Set):
            result: list[tuple[str, ast.expr]] = []
            for element in node.elts:
                if isinstance(element, ast.Starred):
                    result.extend(
                        self._sequence(element.value, module, operation, seen=seen)
                    )
                else:
                    result.append((module, element))
            return result
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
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
                target = child.args[0] if child.args else _keyword(child, "dependency")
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
            if mapped is None and operation.transport == "rpc":
                mapped = next(
                    (
                        base
                        for base in self.source.mro(escape.exception) or []
                        if self.source.rpc_error(base)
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
