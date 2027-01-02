from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import NamedTuple

from .called import ArgumentUse, argument_use
from .declarations import SymbolValue
from .memory import Input, ProjectFact, Result, Topic
from .source import (
    CONTEXT_MANAGERS,
    LIBRARY_VALUE,
    SourceDefinition,
    SourceIndex,
    SymbolEnvironment,
    ValueSource,
)
from .syntax import (
    HTTP_ROUTE_METHODS,
    always_raises,
    class_captures,
    executed_nodes,
    exit_suppression,
    exits,
    extended_names,
    global_names,
    has_two_arguments,
    is_dotted,
    is_generator,
    is_super_call,
    iterated_bindings,
    matched_class,
    nested_statements,
    own_nodes,
    pattern_names,
    possible_values,
    reassigned_names,
    returns_receiver,
    stores,
    subscript_items,
    union_members,
)

_PLAIN_DECORATORS = frozenset(
    {
        "abc.abstractmethod",
        "builtins.classmethod",
        "builtins.property",
        "builtins.staticmethod",
        "functools.cached_property",
    }
)
_CONTEXT_MANAGER_DECORATORS = frozenset(
    {
        "contextlib.contextmanager",
        "contextlib.asynccontextmanager",
    }
)
_LIBRARY_HOOKS = ("__post_init__", "__attrs_post_init__", "model_post_init")
_FIXED_POINT_LIMIT = 20
_SHOWN_CANDIDATES = 3


@dataclass(frozen=True, slots=True)
class _Escape:
    exception: str
    trace: tuple[str, ...]
    line: int
    deferred: bool = False


@dataclass(frozen=True, slots=True)
class UnknownValue:
    message: str
    function: str
    line: int


class ExceptionFlow:
    def __init__(
        self,
        escapes: Iterable[_Escape] = (),
        unknowns: Iterable[UnknownValue] = (),
    ) -> None:
        self._escapes = list(escapes)
        self._unknowns = list(unknowns)

    @property
    def escapes(self) -> tuple[_Escape, ...]:
        return tuple(self._escapes)

    @property
    def unknowns(self) -> tuple[UnknownValue, ...]:
        return tuple(self._unknowns)

    def extend(self, other: ExceptionFlow) -> None:
        self._escapes.extend(other.escapes)
        self._unknowns.extend(other.unknowns)

    def add_escapes(self, escapes: Iterable[_Escape]) -> None:
        self._escapes.extend(escapes)

    def add_unknown(self, unknown: UnknownValue) -> None:
        self._unknowns.append(unknown)

    def add_unknowns(self, unknowns: Iterable[UnknownValue]) -> None:
        self._unknowns.extend(unknowns)

    def retain_escapes(self, predicate: Callable[[_Escape], bool]) -> None:
        self._escapes = [escape for escape in self._escapes if predicate(escape)]

    def defer(self) -> None:
        self._escapes = [replace(escape, deferred=True) for escape in self._escapes]

    def deduplicate(self, signature: Callable[[_Escape], _Signature]) -> None:
        first: dict[_Signature, _Escape] = {}
        for item in self._escapes:
            known = first.get(signature(item))
            if known is None or len(item.trace) < len(known.trace):
                first[signature(item)] = item
        self._escapes = list(first.values())
        self._unknowns = list(dict.fromkeys(self._unknowns))


class ContractAnalyzer:
    def __init__(
        self,
        source: SourceIndex,
        *,
        watched: Mapping[str, Set[str]] = MappingProxyType({}),
    ) -> None:
        self.source = source
        self._watched = watched
        self._summaries: dict[_SummaryKey, _Summary] = {}
        self._partial: dict[str, tuple[_Escape, ...]] = {}
        self._pending: list[set[str]] = []
        self._declarations: dict[int, dict[str, ast.expr]] = {}
        self._extended: dict[int, Set[str]] = {}
        self._reassigned: dict[int, Set[str]] = {}
        self._closures: dict[str, SymbolEnvironment] = {}
        self._captured: list[dict[str, SymbolEnvironment]] = []
        self._jumps: list[list[SymbolEnvironment]] = []
        self._provider_flow: ExceptionFlow | None = None

    def providers(self) -> ExceptionFlow:
        if self._provider_flow is None:
            self._provider_flow = ExceptionFlow()
            for factory in self.source.provider_factories():
                if isinstance(factory.node, ast.ClassDef):
                    provided = self._construct(
                        factory, factory, (), line=factory.node.lineno
                    )
                else:
                    provided = self.function(factory, iterated=True)
                self._provider_flow.extend(provided)
        return self._provider_flow

    def function(
        self,
        function: SourceDefinition,
        stack: tuple[str, ...] = (),
        *,
        iterated: bool = False,
        receiver: str | None = None,
        type_arguments: tuple[str, ...] = (),
        dependency_transport: str | None = None,
        callables: _Callables = (),
        exact: bool = False,
    ) -> ExceptionFlow:
        summary_key = _SummaryKey(
            function.name,
            iterated,
            receiver,
            type_arguments,
            dependency_transport,
            callables,
            not stack,
            exact and receiver is not None and bool(self.source.subclasses(receiver)),
            frozenset(
                name
                for name, value in self._closures.get(function.name, {}).items()
                if value.exact and value.instance
            ),
        )
        if summary_key.frame in stack:
            if self._pending:
                self._pending[-1].add(summary_key.frame)
            return ExceptionFlow(self._partial.get(summary_key.frame, ()))
        summary = self._summaries.get(summary_key) or self._recalled(summary_key)
        if summary is not None:
            self.source.record_usage(summary.inputs)
            if self._captured:
                self._captured[-1].update(summary.closures)
            return ExceptionFlow(list(summary.escapes), list(summary.unknowns))
        with self.source.track_usage():
            self.source.use(function)
            self._captured.append({})
            flow, pending = self._fixed_point(function, stack, summary_key)
            closures = self._captured.pop()
            if self._captured:
                self._captured[-1].update(closures)
            if self._pending:
                self._pending[-1].update(pending)
            if not pending:
                captured = {ProjectFact(Topic.CLOSURE, name) for name in closures}
                summary = _Summary(
                    tuple(flow.escapes),
                    tuple(flow.unknowns),
                    self.source.inputs - captured,
                    closures,
                )
                self._summaries[summary_key] = summary
                self._store(summary_key, summary)
            return flow

    def construct(
        self, definition: SourceDefinition, function: SourceDefinition, *, line: int
    ) -> ExceptionFlow:
        return self._construct(definition, function, (), line=line)

    def expression(
        self,
        node: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        awaited: bool = False,
        iterated: bool = False,
    ) -> ExceptionFlow:
        match node:
            case ast.Await():
                return self.expression(
                    node.value,
                    function,
                    env,
                    stack=stack,
                    awaited=True,
                    iterated=iterated,
                )
            case ast.Lambda():
                return ExceptionFlow()
            case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
                return self._comprehended(
                    node, function, env, stack=stack, iterated=iterated
                )
            case ast.Call():
                return self._invocation(
                    node, function, env, stack=stack, awaited=awaited, iterated=iterated
                )
        flow = ExceptionFlow()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                flow.extend(self.expression(child, function, env, stack=stack))
        if isinstance(node, ast.NamedExpr):
            value = self.source.infer(node.value, function.module, env)
            known = env.get(node.target.id, value)
            env[node.target.id] = value if known == value else value.widened()
        if isinstance(node, ast.Attribute):
            flow.extend(self._property(node, function, env, stack=stack))
        return flow

    def block(
        self,
        body: list[ast.stmt],
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        reraised: tuple[_Escape, ...] | None = None,
        reraised_name: str | None = None,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        scope = _Scope(stack, reraised, reraised_name, iterated_bindings(body))
        for node in body:
            if isinstance(node, ast.Raise):
                flow.extend(self._raise(node, function, env, scope=scope))
                break
            if isinstance(node, ast.Return):
                if node.value:
                    flow.extend(self.expression(node.value, function, env, stack=stack))
                break
            if isinstance(node, ast.If):
                branched, ended = self._conditional(node, function, env, scope=scope)
                flow.extend(branched)
                if ended:
                    break
                continue
            if isinstance(node, ast.Break | ast.Continue) and self._jumps:
                self._jumps[-1].append(env.copy())
            flow.extend(self._statement(node, function, env, scope=scope))
        return flow

    def _conditional(
        self,
        node: ast.If,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> tuple[ExceptionFlow, bool]:
        flow = self.expression(node.test, function, env, stack=scope.stack)
        condition = self.source.condition(node.test, function.module, env)
        paths: list[SymbolEnvironment] = []
        for branch, taken in ((node.body, True), (node.orelse, False)):
            if condition is not None and condition != taken:
                continue
            narrowed = self._narrowed(
                node.test, function, env, negated=not taken
            ).copy()
            flow.extend(self._path(branch, function, narrowed, scope=scope))
            if not exits(branch):
                paths.append(narrowed)
        self._settle(node, env, paths)
        if exits(node.body) and not node.orelse:
            env.update(self._narrowed(node.test, function, env, negated=True))
        selected = node.body if condition else node.orelse
        ended = condition is not None and any(
            isinstance(statement, ast.Return | ast.Raise) for statement in selected
        )
        return flow, ended

    def _fixed_point(
        self,
        function: SourceDefinition,
        stack: tuple[str, ...],
        key: _SummaryKey,
    ) -> tuple[ExceptionFlow, set[str]]:
        flow = ExceptionFlow()
        pending: set[str] = set()
        for _ in range(_FIXED_POINT_LIMIT):
            self._pending.append(set())
            flow = self._analyze_function(function, stack, key)
            previous = self._partial.get(key.frame, ())
            flow.add_escapes(previous)
            flow.deduplicate(self._signature)
            pending = self._pending.pop()
            recursive = key.frame in pending
            pending.discard(key.frame)
            known = {self._signature(item) for item in previous}
            if (
                not recursive
                or {self._signature(item) for item in flow.escapes} <= known
            ):
                break
            self._partial[key.frame] = flow.escapes
        else:
            flow.add_unknown(
                UnknownValue(
                    "recursive call did not converge",
                    function.name,
                    function.node.lineno,
                )
            )
        self._partial.pop(key.frame, None)
        return flow, pending

    def _signature(self, escape: _Escape) -> _Signature:
        frames = self._watched.get(escape.exception, frozenset())
        return _Signature(
            escape.exception,
            escape.deferred,
            frozenset(frames).intersection(escape.trace),
        )

    def _analyze_function(
        self,
        function: SourceDefinition,
        stack: tuple[str, ...],
        key: _SummaryKey,
    ) -> ExceptionFlow:
        node = function.node
        assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        flow = ExceptionFlow()
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            name = self.source.resolve(target, function.module)
            if name == "abc.abstractmethod":
                return ExceptionFlow(
                    unknowns=[
                        UnknownValue(
                            "abstract implementation", function.name, node.lineno
                        )
                    ]
                )
            if (
                _operation_decorator(decorator)
                or self.source.origin(target, function.module) is not None
                or self._router_operation(target, function.module)
            ):
                continue
            flow.add_unknown(
                UnknownValue("unresolved decorator", function.name, decorator.lineno)
            )
        env = {
            **self._closure(function),
            **self.source.environment(
                function,
                key.receiver,
                key.dependency_transport,
                type_arguments=key.type_arguments,
                exact=key.exact,
            ),
        }
        if key.entry:
            env.update(self.source.injected_classes(function))
        for name, value in key.callables:
            env[name] = _declared_callable(value, env.get(name))
        body = self.block(node.body, function, env, stack=(*stack, key.frame))
        if not key.iterated and is_generator(node):
            body.defer()
        flow.extend(body)
        return flow

    def _router_operation(self, target: ast.expr, module: str) -> bool:
        if not isinstance(target, ast.Attribute):
            return False
        operations = _ROUTER_OPERATIONS.get(target.attr)
        if operations is None:
            return False
        scope, owner = self.source.value(target.value, module)
        _, owner = self.source.aliased(owner, scope)
        return isinstance(owner, ast.Attribute) and owner.attr == operations

    def _statement(  # noqa: C901, PLR0911, PLR0912 -- one branch per syntax form
        self,
        node: ast.stmt,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        stack = scope.stack
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                return self._definition(node, function, env, scope=scope)
            case ast.Try() | ast.TryStar():
                flow, settled = self._try(node, function, env, scope=scope)
                self._invalidate(node, env)
                env.update(settled)
                return flow
            case ast.With() | ast.AsyncWith():
                flow = self._context_manager(node, function, env, scope=scope)
                self._invalidate(node, env)
                return flow
            case ast.While():
                entry = env.copy()
                flow = self.expression(node.test, function, env, stack=stack)
                if self._widen([node.test], entry):
                    flow.extend(
                        self.expression(node.test, function, entry, stack=stack)
                    )
                flow.extend(
                    self._loop_body(node, function, env, scope=scope, skipped=env)
                )
                return flow
            case ast.For() | ast.AsyncFor():
                flow = self._iteration(
                    node.iter,
                    function,
                    env,
                    stack=stack,
                    asynchronous=isinstance(node, ast.AsyncFor),
                )
                skipped = env.copy()
                self._invalidate(node.target, env)
                self._bind_element(node.target, node.iter, function, env=env, local=env)
                flow.extend(
                    self._loop_body(node, function, env, scope=scope, skipped=skipped)
                )
                return flow
            case ast.Assign() | ast.AnnAssign():
                return self._assignment(node, function, env, scope=scope)
            case ast.Expr():
                return self.expression(node.value, function, env, stack=stack)
            case ast.Match():
                return self._match(node, function, env, scope=scope)
            case ast.Import() | ast.ImportFrom():
                for name, target in self.source.imports(node, function.module).items():
                    env[name] = SymbolValue(target, exact=True)
                return ExceptionFlow()
        flow = ExceptionFlow()
        for _, value in ast.iter_fields(node):
            items = value if isinstance(value, list) else [value]
            statements = [item for item in items if isinstance(item, ast.stmt)]
            if statements:
                flow.extend(self._branch(statements, function, env, scope=scope))
            for item in items:
                if not isinstance(item, ast.expr):
                    continue
                if isinstance(getattr(item, "ctx", None), ast.Store | ast.Del):
                    flow.extend(self._target(item, function, env, stack=stack))
                else:
                    flow.extend(self.expression(item, function, env, stack=stack))
        self._invalidate(node, env)
        return flow

    def _loop_body(
        self,
        node: ast.For | ast.AsyncFor | ast.While,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
        skipped: SymbolEnvironment,
    ) -> ExceptionFlow:
        flow, repeated = self._repetition(node, function, env, scope=scope)
        while widened := self._replaced(node, function, env, repeated=repeated):
            env.update(widened)
            if isinstance(node, ast.While):
                flow.extend(
                    self.expression(node.test, function, env, stack=scope.stack)
                )
            again, repeated = self._repetition(node, function, env, scope=scope)
            flow.extend(again)
        finished = env.copy()
        flow.extend(self._path(node.orelse, function, finished, scope=scope))
        changed = self._changed(node, function, env, repeated=repeated)
        self._settle(node, env, [skipped, *repeated, finished], lost=changed)
        return flow

    def _replaced(
        self,
        node: ast.For | ast.AsyncFor | ast.While,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        repeated: Sequence[SymbolEnvironment],
    ) -> SymbolEnvironment:
        widened: SymbolEnvironment = {}
        for item, _ in stores(node):
            key = self.source.key(item)
            value = env.get(key)
            if value is None and isinstance(item, ast.Attribute):
                value = self.source.infer(item, function.module, env)
            if value is None or not value.exact:
                continue
            if any(path.get(key) != value for path in repeated):
                widened[key] = value.widened()
        return widened

    def _repetition(
        self,
        node: ast.For | ast.AsyncFor | ast.While,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> tuple[ExceptionFlow, list[SymbolEnvironment]]:
        self._jumps.append([])
        body = env.copy()
        flow = self._path(node.body, function, body, scope=scope)
        return flow, [body, *self._jumps.pop()]

    def _changed(
        self,
        node: ast.For | ast.AsyncFor | ast.While,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        repeated: Sequence[SymbolEnvironment],
    ) -> set[str]:
        header = node.test if isinstance(node, ast.While) else node.target
        rebound = {self.source.key(item) for item, _ in stores(header)}
        changed: set[str] = set()
        for item, _ in stores(node):
            key = self.source.key(item)
            if key in rebound or all(
                _widened(path.get(key)) == _widened(env.get(key)) for path in repeated
            ):
                continue
            if self.source.infer(item, function.module, env) != SymbolValue():
                changed.add(key)
        return self._affected(node, changed) if changed else changed

    def _affected(
        self, node: ast.For | ast.AsyncFor | ast.While, changed: set[str]
    ) -> set[str]:
        steps: list[ast.AST] = list(nested_statements([*node.body, *node.orelse]))
        if isinstance(node, ast.While):
            steps.append(node.test)
        feeds: dict[str, set[str]] = {}
        for step in steps:
            names = [
                item
                for item in own_nodes(step)
                if isinstance(item, ast.Name | ast.Attribute)
            ]
            written = {
                self.source.key(item)
                for item in names
                if isinstance(item.ctx, ast.Store)
            }
            for item in names:
                if not isinstance(item.ctx, ast.Store):
                    feeds.setdefault(self.source.key(item), set()).update(written)
        affected = set(changed)
        pending = list(changed)
        while pending:
            for key in feeds.get(pending.pop(), set()) - affected:
                affected.add(key)
                pending.append(key)
        return affected

    def _narrowed(
        self,
        test: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        negated: bool = False,
    ) -> SymbolEnvironment:
        combined = ast.Or if negated else ast.And
        tests = (
            test.values
            if isinstance(test, ast.BoolOp) and isinstance(test.op, combined)
            else [test]
        )
        if negated:
            tests = [
                item.operand
                for item in tests
                if isinstance(item, ast.UnaryOp) and isinstance(item.op, ast.Not)
            ]
        narrowed = env
        for item in tests:
            if not isinstance(item, ast.Call) or not has_two_arguments(item):
                continue
            if not isinstance(item.args[0], ast.Name | ast.Attribute):
                continue
            called = self.source.resolve(item.func, function.module, env)
            if called != "builtins.isinstance":
                continue
            name = self.source.resolve(item.args[1], function.module, env)
            if not name:
                continue
            definition = self.source.definition(name)
            if (
                definition is not None and isinstance(definition.node, ast.ClassDef)
            ) or self.source.library(name):
                narrowed = {
                    **narrowed,
                    self.source.key(item.args[0]): SymbolValue(name, instance=True),
                }
        return narrowed

    def _branch(
        self,
        body: list[ast.stmt],
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        return self._path(body, function, env.copy(), scope=scope)

    def _definition(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        for expression in node.decorator_list:
            flow.extend(self.expression(expression, function, env, stack=scope.stack))
        if isinstance(node, ast.ClassDef):
            for expression in [*node.bases, *(item.value for item in node.keywords)]:
                flow.extend(
                    self.expression(expression, function, env, stack=scope.stack)
                )
            flow.extend(self._branch(node.body, function, env, scope=scope))
            env[node.name] = SymbolValue()
            return flow
        for expression in [
            *node.args.defaults,
            *(value for value in node.args.kw_defaults if value),
        ]:
            flow.extend(self.expression(expression, function, env, stack=scope.stack))
        local = self.source.local_definition(node)
        env[node.name] = SymbolValue(local.name if local else "")
        if local is not None:
            captured = env.copy()
            for name in self._reassigned_names(function) & captured.keys():
                captured[name] = captured[name].widened()
            self._capture(local.name, captured)
        for name in global_names(node) & env.keys():
            env[name] = env[name].widened()
        return flow

    def _raise(
        self,
        node: ast.Raise,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        if node.exc is None:
            if scope.reraised is None:
                flow.add_unknown(
                    UnknownValue("unresolved re-raise", function.name, node.lineno)
                )
            else:
                flow.add_escapes(scope.reraised)
            return flow
        flow.extend(self.expression(node.exc, function, env, stack=scope.stack))
        if node.cause:
            flow.extend(self.expression(node.cause, function, env, stack=scope.stack))
        exception = node.exc
        if (
            isinstance(exception, ast.Name)
            and exception.id == scope.reraised_name
            and scope.reraised is not None
        ):
            flow.add_escapes(scope.reraised)
            return flow
        names = self._raised_types(exception, function, env)
        flow.add_escapes(
            _Escape(name, (function.name,), node.lineno) for name in names if name
        )
        if None in names:
            call = exception.value if isinstance(exception, ast.Await) else exception
            repair = (
                "Give the helper a precise return type"
                if isinstance(call, ast.Call)
                else "Use a precise exception type"
            )
            flow.add_unknown(
                UnknownValue(
                    f"unresolved raised exception: {ast.unparse(exception)}. {repair}",
                    function.name,
                    node.lineno,
                )
            )
        return flow

    def _raised_types(
        self, expression: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> list[str | None]:
        value = self.source.infer(expression, function.module, env)
        if value.subclassed and self.source.subclasses(value.name):
            return [None]
        broad = self.source.broad_exception(value, expression, function.module, env=env)
        if not broad and (value.name or not value.instance):
            if value.name and self.source.exception(value.name):
                return [value.name]
            return [] if value.name and self.source.library(value.name) else [None]
        call = expression.value if isinstance(expression, ast.Await) else expression
        if not isinstance(call, ast.Call):
            return [None]
        targets = self._targets(call, function, env)
        if not targets:
            return [None]
        returned: list[str | None] = []
        for target in targets:
            if broad:
                returned.extend(
                    self.source.returned_exceptions(
                        target, self._site_environment(target)
                    )
                )
            else:
                returned.extend(self.source.exception_union(target))
        return returned

    def _try(
        self,
        node: ast.Try | ast.TryStar,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> tuple[ExceptionFlow, SymbolEnvironment]:
        flow = ExceptionFlow()
        completed = env.copy()
        attempted = self.block(
            node.body,
            function,
            completed,
            stack=scope.stack,
            reraised=scope.reraised,
            reraised_name=scope.reraised_name,
        )
        flow.add_unknowns(attempted.unknowns)
        remaining = list(attempted.escapes)
        interrupted = env.copy()
        self._widen(node.body, interrupted)
        for handler in node.handlers:
            types = (
                handler.type.elts
                if isinstance(handler.type, ast.Tuple)
                else [handler.type]
            )
            names = [
                name
                for item in types
                if item is not None
                and (name := self.source.resolve(item, function.module, env))
            ]
            caught = [
                item
                for item in remaining
                if not item.deferred
                and (
                    handler.type is None
                    or any(
                        name in (self.source.mro(item.exception) or ())
                        for name in names
                    )
                )
            ]
            if isinstance(node, ast.Try):
                remaining = [item for item in remaining if item not in caught]
            handler_env = interrupted.copy()
            if handler.name:
                caught_types = list(dict.fromkeys(item.exception for item in caught))
                bound = caught_types if caught_types else names
                handler_env[handler.name] = SymbolValue(
                    bound[0] if len(bound) == 1 else "", instance=True
                )
            flow.extend(
                self.block(
                    handler.body,
                    function,
                    handler_env,
                    stack=scope.stack,
                    reraised=tuple(caught),
                    reraised_name=handler.name,
                )
            )
        flow.add_escapes(remaining)
        flow.extend(self._branch(node.orelse, function, completed, scope=scope))
        self._widen([*node.handlers, *node.orelse], interrupted)
        flow.extend(self._branch(node.finalbody, function, interrupted, scope=scope))
        if not all(exits(handler.body) for handler in node.handlers):
            return flow, {}
        rebound = env.copy()
        self._invalidate(ast.Module(body=node.finalbody, type_ignores=[]), rebound)
        settled = {
            key: value
            for key, value in completed.items()
            if env.get(key) != value and rebound.get(key) == env.get(key)
        }
        return flow, settled

    def _comprehended(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        iterated: bool,
    ) -> ExceptionFlow:
        flow = self._comprehension(node, function, env, stack=stack)
        if self._widen([node], env):
            flow.extend(self._comprehension(node, function, env, stack=stack))
        if isinstance(node, ast.GeneratorExp) and not iterated:
            flow.defer()
        return flow

    def _widen(self, nodes: Iterable[ast.AST], env: SymbolEnvironment) -> bool:
        changed = False
        for node in nodes:
            for item, _ in stores(node):
                key = self.source.key(item)
                if key in env and env[key].exact:
                    env[key] = env[key].widened()
                    changed = True
        return changed

    def _assignment(
        self,
        node: ast.Assign | ast.AnnAssign,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        stack = scope.stack
        flow = ExceptionFlow()
        if node.value is not None:
            flow.extend(
                self.expression(
                    node.value,
                    function,
                    env,
                    stack=stack,
                    iterated=node.value in scope.iterated,
                )
            )
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            flow.extend(self._target(target, function, env, stack=stack))
        inferred = SymbolValue()
        if isinstance(node, ast.AnnAssign):
            inferred = self.source.typed(node.annotation, function.module)
        if node.value is not None:
            value = self.source.infer(node.value, function.module, env)
            inferred = (
                value.declared_as(inferred)
                if inferred.name
                else _declared_callable(value, inferred)
            )
        unpacked = [
            self._unpacked(target, node.value, function=function, env=env)
            for target in targets
        ]
        for target, values in zip(targets, unpacked, strict=True):
            if isinstance(target, ast.Name | ast.Attribute):
                self._bind(target, inferred, function, env=env)
            elif values is not None:
                assert isinstance(target, ast.Tuple | ast.List)
                for element, value in zip(target.elts, values, strict=True):
                    if isinstance(element, ast.Name | ast.Attribute):
                        self._bind(element, value, function, env=env)
                    else:
                        self._invalidate(element, env)
            else:
                self._invalidate(target, env)
        return flow

    def _unpacked(
        self,
        target: ast.expr,
        value: ast.expr | None,
        *,
        function: SourceDefinition,
        env: SymbolEnvironment,
    ) -> list[SymbolValue] | None:
        if isinstance(target, ast.Tuple | ast.List) and value is not None:
            return self.source.unpack(target, value, function.module, env=env)
        return None

    def _bind(
        self,
        target: ast.Name | ast.Attribute,
        value: SymbolValue,
        function: SourceDefinition,
        *,
        env: SymbolEnvironment,
    ) -> None:
        if isinstance(target, ast.Name):
            declared = self._declared(function).get(target.id)
            if declared is not None:
                annotated = self.source.typed(declared, function.module)
                value = (
                    _declared_callable(value, annotated)
                    if annotated.returns is not None
                    else value.declared_as(annotated)
                )
            elif target.id in self._extended_names(function):
                value = replace(value, arguments=())
        env[self.source.key(target)] = value

    def _declared(self, function: SourceDefinition) -> dict[str, ast.expr]:
        node = function.node
        if id(node) not in self._declarations:
            self._declarations[id(node)] = (
                {
                    child.target.id: child.annotation
                    for child in executed_nodes(node.body)
                    if isinstance(child, ast.AnnAssign)
                    and isinstance(child.target, ast.Name)
                }
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                else {}
            )
        return self._declarations[id(node)]

    def _extended_names(self, function: SourceDefinition) -> Set[str]:
        node = function.node
        if id(node) not in self._extended:
            self._extended[id(node)] = extended_names(node)
        return self._extended[id(node)]

    def _reassigned_names(self, function: SourceDefinition) -> Set[str]:
        node = function.node
        if id(node) not in self._reassigned:
            self._reassigned[id(node)] = reassigned_names(node)
        return self._reassigned[id(node)]

    def _match(
        self,
        node: ast.Match,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        flow = self.expression(node.subject, function, env, stack=scope.stack)
        captured: set[str] = set()
        paths = [env]
        for case in node.cases:
            local = env.copy()
            names = pattern_names(case.pattern)
            captured.update(names)
            for name in names:
                local[name] = SymbolValue()
            narrowed = {
                name: self._matched(matched, function, env)
                for name, matched in class_captures(case.pattern).items()
            }
            subject = matched_class(case.pattern)
            if subject is not None and isinstance(
                node.subject, ast.Name | ast.Attribute
            ):
                narrowed[self.source.key(node.subject)] = self._matched(
                    subject, function, env
                )
            local.update(
                (name, value) for name, value in narrowed.items() if value is not None
            )
            if case.guard is not None:
                flow.extend(
                    self.expression(case.guard, function, local, stack=scope.stack)
                )
            flow.extend(self._path(case.body, function, local, scope=scope))
            if not exits(case.body):
                paths.append(local)
        self._settle(node, env, paths)
        for name in captured:
            env[name] = SymbolValue()
        return flow

    def _matched(
        self, matched: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> SymbolValue | None:
        name = self.source.resolve(matched, function.module, env) or ""
        definition = self.source.definition(name)
        if (
            definition is not None and isinstance(definition.node, ast.ClassDef)
        ) or self.source.library(name):
            return SymbolValue(name, instance=True)
        return None

    def _settle(
        self,
        node: ast.AST,
        env: SymbolEnvironment,
        paths: Sequence[SymbolEnvironment],
        *,
        lost: Set[str] = frozenset(),
    ) -> None:
        stored = [(self.source.key(item), scoped) for item, scoped in stores(node)]
        unknown = {key for key, scoped in stored if scoped} | lost
        settled: SymbolEnvironment = {}
        for key, _ in stored:
            values = {path.get(key) for path in paths}
            if len(values) > 1:
                values = {_widened(value) for value in values}
            value = values.pop() if len(values) == 1 and key not in unknown else None
            settled[key] = value if value is not None else SymbolValue()
        env.update(settled)

    def _path(
        self,
        body: list[ast.stmt],
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
    ) -> ExceptionFlow:
        return self.block(
            body,
            function,
            env,
            stack=scope.stack,
            reraised=scope.reraised,
            reraised_name=scope.reraised_name,
        )

    def _target(
        self,
        node: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        match node:
            case ast.Attribute(value=value):
                flow.extend(self.expression(value, function, env, stack=stack))
            case ast.Subscript(value=value, slice=index):
                flow.extend(self.expression(value, function, env, stack=stack))
                flow.extend(self.expression(index, function, env, stack=stack))
            case ast.Starred(value=value):
                flow.extend(self._target(value, function, env, stack=stack))
            case ast.Tuple(elts=elements) | ast.List(elts=elements):
                for element in elements:
                    flow.extend(self._target(element, function, env, stack=stack))
        return flow

    def _invocation(  # noqa: C901, PLR0912 -- one branch per syntax form
        self,
        node: ast.Call,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        for argument in [*node.args, *(kw.value for kw in node.keywords)]:
            flow.extend(
                self.expression(
                    argument,
                    function,
                    env,
                    stack=stack,
                    iterated=isinstance(argument, ast.GeneratorExp),
                )
            )
        attribute = self.source.literal_getattr(node, function.module, env)
        if attribute is not None:
            flow.extend(self._property(attribute, function, env, stack=stack))
            return flow
        read = self._computed_getattr(node, function, env, stack=stack)
        if read is not None:
            flow.extend(read)
            return flow
        if isinstance(node.func, ast.Attribute) and is_super_call(node.func.value):
            flow.extend(
                self._super_call(
                    node, function, env, stack=stack, awaited=awaited, iterated=iterated
                )
            )
            return flow
        target = self.source.infer(node.func, function.module, env)
        name = target.name or self.source.resolve(node.func, function.module, env)
        definition = self.source.definition(name or "")
        if definition and isinstance(
            node.func, ast.Attribute | ast.Call | ast.Subscript
        ):
            flow.extend(self.expression(node.func, function, env, stack=stack))
        if name and name.startswith("builtins.") and self.source.exception(name):
            return flow
        if definition and self.source.getter(definition):
            flow.add_unknown(_unresolved("call", node.func, function))
            return flow
        if definition and isinstance(definition.node, ast.ClassDef):
            if target.instance:
                flow.extend(
                    self._instance_call(
                        node,
                        definition,
                        function,
                        stack=stack,
                        awaited=awaited,
                        iterated=iterated,
                        exact=target.exact,
                    )
                )
            else:
                flow.extend(
                    self._constructed(
                        replace(target, name=definition.name),
                        function,
                        stack=stack,
                        line=node.lineno,
                    )
                )
        elif definition and definition.owner and self.source.abstract(definition):
            flow.extend(
                self._dispatch(
                    node,
                    definition,
                    function,
                    stack=stack,
                    awaited=awaited,
                    iterated=iterated,
                )
            )
        elif definition:
            flow.extend(self._lambdas(node, definition, function, env=env, stack=stack))
            candidates = [(definition, target.receiver)]
            if (
                definition.owner
                and isinstance(node.func, ast.Attribute)
                and not target.exact
            ):
                receiver = self.source.resolve(node.func.value, function.module, env)
                if (
                    receiver
                    and not self.source.classmethod(definition)
                    and (
                        receiver != definition.owner
                        or self.source.infer(
                            node.func.value, function.module, env
                        ).instance
                    )
                ):
                    candidates.extend(self._overrides(receiver, node.func.attr))
            for candidate, receiver_type in dict(candidates).items():
                type_arguments = (
                    target.arguments if candidate.owner == target.receiver else ()
                )
                flow.extend(
                    self._call(
                        candidate,
                        function,
                        stack=stack,
                        awaited=awaited,
                        iterated=iterated,
                        receiver=receiver_type,
                        exact=target.exact,
                        type_arguments=type_arguments,
                        transport=self._transport(node, candidate, function, env=env),
                        callables=self._callables(node, candidate, function, env=env),
                    )
                )
        else:
            flow.extend(
                self._library_call(
                    node, function, env, stack=stack, awaited=awaited, iterated=iterated
                )
            )
        return flow

    def _instance_call(
        self,
        node: ast.Call,
        definition: SourceDefinition,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
        exact: bool,
    ) -> ExceptionFlow:
        method = self.source.method(definition.name, "__call__")
        if method is None:
            return ExceptionFlow(
                unknowns=[
                    UnknownValue(
                        f"unresolved callable instance: {ast.unparse(node.func)}",
                        function.name,
                        node.lineno,
                    )
                ]
            )
        if self.source.abstract(method):
            return self._dispatch(
                node, method, function, stack=stack, awaited=awaited, iterated=iterated
            )
        return self._call(
            method,
            function,
            stack=stack,
            awaited=awaited,
            iterated=iterated,
            receiver=definition.name,
            exact=exact,
        )

    def _library_call(
        self,
        node: ast.Call,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        func = node.func
        match func:
            case ast.Attribute() | ast.Subscript():
                flow.extend(self.expression(func, function, env, stack=stack))
            case ast.Call() if (
                self.source.resolve(func.func, function.module, env)
                == "builtins.getattr"
            ):
                for argument in func.args:
                    flow.extend(self.expression(argument, function, env, stack=stack))
            case ast.Call():
                flow.extend(self.expression(func, function, env, stack=stack))
        library = self.source.library_callable(func, function.module, env)
        if not library and isinstance(func, ast.Attribute):
            imported = self.source.resolve(func.value, function.module, env)
            unlocated = imported is not None and self.source.unlocated(imported)
        else:
            unlocated = False
        if not library and not unlocated and isinstance(func, ast.Attribute):
            flow.extend(
                self._receiver_call(
                    node,
                    func,
                    function,
                    env=env,
                    stack=stack,
                    awaited=awaited,
                    iterated=iterated,
                )
            )
            return flow
        if not library:
            flow.add_unknown(_unresolved("call", node.func, function))
            return flow
        flow.extend(self._callbacks(node, function, env, stack=stack))
        return flow

    def _receiver_call(
        self,
        node: ast.Call,
        func: ast.Attribute,
        function: SourceDefinition,
        *,
        env: SymbolEnvironment,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow:
        owner = self._receiver_class(func.value, function, env)
        receiver = self.source.infer(func.value, function.module, env)
        if owner is None:
            known = receiver.instance and self.source.library(receiver.name)
            candidates = () if known else self._accepting(node, func.attr)
            if not candidates:
                return self._callbacks(node, function, env, stack=stack)
            message = _unknown_receiver(
                f"call {ast.unparse(func)}", func.value, candidates
            )
            return ExceptionFlow(
                unknowns=[UnknownValue(message, function.name, node.lineno)]
            )
        method = self.source.method(owner, func.attr)
        if method is not None and self._plain_method(method):
            return self._method_call(
                node,
                method,
                owner,
                function=function,
                env=env,
                stack=stack,
                awaited=awaited,
                iterated=iterated,
                exact=receiver.exact and receiver.instance,
            )
        if self.source.attribute(owner, func.attr):
            held = self._held(
                node,
                owner,
                function=function,
                stack=stack,
                awaited=awaited,
                iterated=iterated,
            )
            if held is None:
                return ExceptionFlow(
                    unknowns=[_unresolved("call", node.func, function)]
                )
            return held
        return self._inherited_call(
            node,
            func,
            owner,
            function=function,
            env=env,
            stack=stack,
            awaited=awaited,
            iterated=iterated,
            exact=receiver.exact and receiver.instance,
        )

    def _inherited_call(
        self,
        node: ast.Call,
        func: ast.Attribute,
        owner: str,
        *,
        function: SourceDefinition,
        env: SymbolEnvironment,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
        exact: bool,
    ) -> ExceptionFlow:
        overrides = [] if exact else self._overrides(owner, func.attr)
        if not overrides and self._unresolved_member(owner, func.attr):
            return ExceptionFlow(unknowns=[_unresolved("call", node.func, function)])
        flow = ExceptionFlow()
        for candidate, receiver_type in overrides:
            flow.extend(
                self._call(
                    candidate,
                    function,
                    stack=stack,
                    awaited=awaited,
                    iterated=iterated,
                    receiver=receiver_type,
                )
            )
        flow.extend(self._hooks(owner, function, stack, exact=exact))
        flow.extend(self._callbacks(node, function, env, stack=stack))
        return flow

    def _callbacks(
        self,
        node: ast.Call,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
    ) -> ExceptionFlow:
        name = self.source.origin(node.func, function.module, env) or (
            node.func.attr if isinstance(node.func, ast.Attribute) else ""
        )
        arguments: list[tuple[int | str | None, ast.expr]] = [
            *enumerate(node.args),
            *((keyword.arg, keyword.value) for keyword in node.keywords),
        ]
        flow = ExceptionFlow()
        for position, argument in arguments:
            flow.extend(
                self._callback(
                    argument,
                    function,
                    env,
                    stack=stack,
                    use=argument_use(name, position),
                )
            )
        return flow

    def _plain_method(self, method: SourceDefinition) -> bool:
        return isinstance(
            method.node, ast.FunctionDef | ast.AsyncFunctionDef
        ) and not self.source.getter(method)

    def _accepting(self, node: ast.Call, name: str) -> list[str]:
        result = []
        for candidate in self.source.candidates(name):
            definition = self.source.candidate_signature(candidate)
            if definition is None:
                owner = candidate.rpartition(".")[0]
                field = self.source.fields(owner).get(name)
                if field is not None and self._uncallable_instance(field):
                    continue
            elif not _accepts(definition, node, bound=not self._unbound(definition)):
                continue
            result.append(candidate)
        return result

    def _uncallable_instance(self, field: SymbolValue) -> bool:
        held = self.source.definition(field.name)
        if held is None or not isinstance(held.node, ast.ClassDef):
            return False
        return field.instance and self.source.method(held.name, "__call__") is None

    def _unbound(self, definition: SourceDefinition) -> bool:
        node = definition.node
        return definition.owner is None or (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and any(
                self.source.resolve(decorator, definition.module)
                == "builtins.staticmethod"
                for decorator in node.decorator_list
            )
        )

    def _computed_getattr(
        self,
        node: ast.Call,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
    ) -> ExceptionFlow | None:
        if (
            self.source.resolve(node.func, function.module, env) != "builtins.getattr"
            or node.keywords
            or len(node.args) not in {2, 3}
        ):
            return None
        receiver = node.args[0]
        value = self.source.infer(receiver, function.module, env)
        if value.instance and self.source.library(value.name):
            return ExceptionFlow()
        owner = self._receiver_class(receiver, function, env)
        if owner is None or not value.instance:
            return None
        lineage = self.source.lineage(owner)
        classes = [
            *(lineage[0] if lineage else [owner]),
            *(() if value.exact else self.source.subclasses(owner)),
        ]
        flow = ExceptionFlow()
        definitions = self.source.definitions
        for name in dict.fromkeys(classes):
            definition = definitions[name]
            assert isinstance(definition.node, ast.ClassDef)
            for member in definition.node.body:
                getter = definitions.get(f"{name}.{getattr(member, 'name', '')}")
                if getter is None or not self._computes_attribute(getter):
                    continue
                flow.extend(
                    self._traced(function, self.function(getter, stack, receiver=name))
                )
        return flow

    def _computes_attribute(self, definition: SourceDefinition) -> bool:
        if self.source.abstract(definition):
            return False
        return self.source.getter(definition) or definition.node.name in {
            "__getattr__",
            "__getattribute__",
        }

    def _method_call(
        self,
        node: ast.Call,
        method: SourceDefinition,
        owner: str,
        *,
        function: SourceDefinition,
        env: SymbolEnvironment,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
        exact: bool,
    ) -> ExceptionFlow:
        if self.source.abstract(method):
            return self._dispatch(
                node, method, function, stack=stack, awaited=awaited, iterated=iterated
            )
        assert isinstance(node.func, ast.Attribute)
        flow = self._lambdas(node, method, function, env=env, stack=stack)
        overrides = [] if exact else self._overrides(owner, node.func.attr)
        candidates = [(method, owner), *overrides]
        for candidate, receiver_type in dict(candidates).items():
            flow.extend(
                self._call(
                    candidate,
                    function,
                    stack=stack,
                    awaited=awaited,
                    iterated=iterated,
                    receiver=receiver_type,
                    exact=exact,
                    transport=self._transport(node, candidate, function, env=env),
                    callables=self._callables(node, candidate, function, env=env),
                )
            )
        return flow

    def _property(
        self,
        node: ast.Attribute,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
    ) -> ExceptionFlow:
        name = self.source.resolve(node, function.module, env)
        member = self.source.definition(name or "")
        if member is None or not self.source.getter(member):
            return ExceptionFlow()
        flow = ExceptionFlow()
        if member.owner and self.source.abstract(member):
            candidates = self._implementations(member)
            fields = any(
                node.attr in self.source.fields(implementation)
                for implementation in self._implementing_classes(member.owner)
            )
            if not candidates and not fields and not self._library_port(member):
                flow.add_unknown(
                    UnknownValue(
                        (
                            "abstract method without scanned implementation: "
                            f"{member.name}"
                        ),
                        function.name,
                        node.lineno,
                    )
                )
            for candidate, implementation in candidates.items():
                flow.extend(self.function(candidate, stack, receiver=implementation))
            return flow
        value = self.source.infer(node.value, function.module, env)
        if value.exact and value.instance:
            flow.extend(self.function(member, stack, receiver=value.name, exact=True))
            return flow
        flow.extend(self.function(member, stack))
        receiver = self.source.resolve(node.value, function.module, env)
        if receiver and receiver != member.owner:
            for candidate, receiver_type in self._overrides(receiver, node.attr):
                flow.extend(self.function(candidate, stack, receiver=receiver_type))
        return flow

    def _overrides(
        self, owner: str, name: str
    ) -> list[tuple[SourceDefinition, str | None]]:
        inherited = self.source.method(owner, name)
        result: list[tuple[SourceDefinition, str | None]] = []
        for subclass in self.source.subclasses(owner):
            method = self.source.method(subclass, name)
            if (
                method is not None
                and method != inherited
                and all(method != item for item, _ in result)
            ):
                result.append((method, subclass))
        return result

    def _super_call(
        self,
        node: ast.Call,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow:
        assert isinstance(node.func, ast.Attribute)
        assert isinstance(node.func.value, ast.Call)
        call = node.func.value
        start = (
            self.source.resolve(call.args[0], function.module, env)
            if call.args
            else function.owner
        )
        function_node = function.node
        assert isinstance(function_node, ast.FunctionDef | ast.AsyncFunctionDef)
        positional = [*function_node.args.posonlyargs, *function_node.args.args]
        bound = env.get(positional[0].arg) if positional else None
        receiver = bound.name if bound is not None else ""
        receiver_order = self.source.mro(receiver) if receiver else None
        order = (
            receiver_order
            if receiver_order and start in receiver_order
            else self.source.mro(start or "")
        )
        if start is None or order is None or start not in order:
            return ExceptionFlow(
                unknowns=[
                    UnknownValue(
                        f"unresolved super() call: {ast.unparse(node.func)}",
                        function.name,
                        node.lineno,
                    )
                ]
            )
        following = order[order.index(start) + 1 :]
        method = next(
            (
                self.source.definitions[f"{base}.{node.func.attr}"]
                for base in following
                if f"{base}.{node.func.attr}" in self.source.definitions
            ),
            None,
        )
        if method is None:
            return self._callbacks(node, function, env, stack=stack)
        return self._call(
            method,
            function,
            stack=stack,
            awaited=awaited,
            iterated=iterated,
            receiver=receiver or None,
            exact=bound is not None and bound.exact,
        )

    def _comprehension(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        local = env.copy()
        for generator in node.generators:
            self._invalidate(generator.target, local)
        for index, generator in enumerate(node.generators):
            scope = env if index == 0 else local
            flow.extend(
                self._iteration(
                    generator.iter,
                    function,
                    scope,
                    stack=stack,
                    asynchronous=bool(generator.is_async),
                )
            )
            self._bind_element(
                generator.target, generator.iter, function, env=scope, local=local
            )
            for condition in generator.ifs:
                flow.extend(self.expression(condition, function, local, stack=stack))
        values = (
            [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        )
        for value in values:
            flow.extend(self.expression(value, function, local, stack=stack))
        return flow

    def _bind_element(
        self,
        target: ast.expr,
        iterable: ast.expr,
        function: SourceDefinition,
        *,
        env: SymbolEnvironment,
        local: SymbolEnvironment,
    ) -> None:
        if not isinstance(target, ast.Name):
            return
        element = self.source.infer(iterable, function.module, env).element
        if element:
            local[target.id] = SymbolValue(element, instance=True)

    def _iteration(
        self,
        node: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        asynchronous: bool,
    ) -> ExceptionFlow:
        flow = self.expression(node, function, env, stack=stack, iterated=True)
        value = self.source.infer(node, function.module, env)
        definition = self.source.definition(value.name) if value.instance else None
        if definition is None or not isinstance(definition.node, ast.ClassDef):
            return flow
        names = ("__aiter__", "__anext__") if asynchronous else ("__iter__", "__next__")
        for name in names:
            method = self.source.method(definition.name, name)
            if method is not None:
                flow.extend(
                    self._traced(
                        function,
                        self.function(
                            method,
                            stack,
                            iterated=True,
                            receiver=definition.name,
                            exact=value.exact,
                        ),
                    )
                )
        return flow

    def _context_manager(  # noqa: C901, PLR0912 -- one branch per syntax form
        self,
        node: ast.With | ast.AsyncWith,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        scope: _Scope,
        index: int = 0,
    ) -> ExceptionFlow:
        if index == len(node.items):
            return self.block(
                node.body,
                function,
                env,
                stack=scope.stack,
                reraised=scope.reraised,
                reraised_name=scope.reraised_name,
            )
        item = node.items[index]
        expression = item.context_expr
        wrapped = self._closing_argument(expression, function, env)
        if wrapped is not None and expression in iterated_bindings(
            node.body, entered=item
        ):
            flow = self.expression(
                wrapped, function, env, stack=scope.stack, iterated=True
            )
            local = env.copy()
            assert isinstance(item.optional_vars, ast.Name)
            local[item.optional_vars.id] = self.source.infer(
                wrapped, function.module, env
            )
            flow.extend(
                self._context_manager(
                    node, function, local, scope=scope, index=index + 1
                )
            )
            return flow
        flow = self.expression(expression, function, env, stack=scope.stack)
        local = env.copy()
        if item.optional_vars is not None:
            self._invalidate(item.optional_vars, local)
        suppressed = self._suppressed(expression, function, env)
        if suppressed is not None or self._managed_call(expression, function, env):
            names = suppressed or []
            if isinstance(item.optional_vars, ast.Name) and suppressed is None:
                local[item.optional_vars.id] = self._yielded(expression, function, env)
            inner = self._context_manager(
                node, function, local, scope=scope, index=index + 1
            )
            inner.retain_escapes(
                lambda escape: (
                    escape.deferred
                    or not any(
                        name in (self.source.mro(escape.exception) or ())
                        for name in names
                    )
                )
            )
            flow.extend(inner)
            return flow
        manager = self._context_type(expression, function, env)
        exact = self.source.infer(expression, function.module, env).exact
        asynchronous = isinstance(node, ast.AsyncWith)
        if manager is None:
            unknown = self._unknown_manager(
                expression, function, env, asynchronous=asynchronous
            )
            if unknown is not None:
                flow.add_unknown(unknown)
            entered = self._entered(expression, function, env)
            if isinstance(item.optional_vars, ast.Name) and entered is not None:
                local[item.optional_vars.id] = entered
            flow.extend(
                self._context_manager(
                    node, function, local, scope=scope, index=index + 1
                )
            )
            return flow
        enter = self.source.method(
            manager, "__aenter__" if asynchronous else "__enter__"
        )
        exit_method = self.source.method(
            manager, "__aexit__" if asynchronous else "__exit__"
        )
        if enter is not None:
            flow.extend(
                self._traced(
                    function,
                    self.function(enter, scope.stack, receiver=manager, exact=exact),
                )
            )
            if always_raises(enter.node):
                return flow
            enter_node = enter.node
            if isinstance(item.optional_vars, ast.Name) and isinstance(
                enter_node, ast.FunctionDef | ast.AsyncFunctionDef
            ):
                returned = (
                    self.source.typed(enter_node.returns, enter.module)
                    if enter_node.returns
                    else SymbolValue()
                )
                if returned.name in {"typing.Self", "typing_extensions.Self"} or (
                    enter_node.returns is None and returns_receiver(enter_node)
                ):
                    returned = SymbolValue(manager, instance=True, exact=exact)
                local[item.optional_vars.id] = replace(returned, instance=True)
        inner = self._context_manager(
            node, function, local, scope=scope, index=index + 1
        )
        if exit_method is not None and (
            exit_suppression(exit_method.node) is True
            or always_raises(exit_method.node)
        ):
            inner.retain_escapes(lambda escape: escape.deferred)
        flow.extend(inner)
        if exit_method is not None:
            flow.extend(
                self._traced(
                    function,
                    self.function(
                        exit_method, scope.stack, receiver=manager, exact=exact
                    ),
                )
            )
        return flow

    def _closing_argument(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> ast.expr | None:
        match node:
            case ast.Call(func=func, args=[argument], keywords=[]) if (
                self.source.resolve(func, function.module, env)
                in {"contextlib.aclosing", "contextlib.closing"}
            ):
                return argument
        return None

    def _unknown_manager(
        self,
        node: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        asynchronous: bool,
    ) -> UnknownValue | None:
        library = self.source.origin(node, function.module, env) is not None
        protocol = (
            ("__aenter__", "__aexit__") if asynchronous else ("__enter__", "__exit__")
        )
        candidates = (
            *self.source.candidates(protocol[0]),
            *self.source.candidates(protocol[1]),
        )
        if library or not candidates:
            return None
        message = _unknown_receiver(
            f"context manager {ast.unparse(node)}", node, candidates
        )
        return UnknownValue(message, function.name, node.lineno)

    def _entered(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> SymbolValue | None:
        value = self.source.infer(node, function.module, env)
        if value.name in CONTEXT_MANAGERS and value.arguments and value.arguments[0]:
            return SymbolValue(value.arguments[0], instance=True)
        if self.source.origin(node, function.module, env) is None:
            return None
        if value.instance and self.source.library(value.name):
            return value
        return SymbolValue(LIBRARY_VALUE, instance=True)

    def _suppressed(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> list[str] | None:
        if not (
            isinstance(node, ast.Call)
            and self.source.resolve(node.func, function.module, env)
            == "contextlib.suppress"
        ):
            return None
        names = [
            self.source.resolve(argument, function.module, env)
            for argument in node.args
        ]
        if node.keywords or any(name is None for name in names):
            return []
        return [name for name in names if name is not None]

    def _yielded(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> SymbolValue:
        value = self.source.infer(node, function.module, env)
        if value.name in CONTEXT_MANAGERS and value.arguments and value.arguments[0]:
            return SymbolValue(value.arguments[0], instance=True)
        assert isinstance(node, ast.Call)
        elements = {
            self._returned_element(definition)
            for definition in self._targets(node, function, env)
        }
        element = elements.pop() if len(elements) == 1 else ""
        return SymbolValue(element, instance=True) if element else SymbolValue()

    def _returned_element(self, definition: SourceDefinition) -> str:
        node = definition.node
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns:
            return self.source.element(node.returns, definition.module)
        return ""

    def _managed_call(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> bool:
        if not isinstance(node, ast.Call):
            return False
        targets = self._targets(node, function, env)
        return bool(targets) and all(self._managed(item) for item in targets)

    def _targets(
        self, node: ast.Call, function: SourceDefinition, env: SymbolEnvironment
    ) -> list[SourceDefinition]:
        target = self.source.infer(node.func, function.module, env)
        definition = self.source.definition(
            target.name or self.source.resolve(node.func, function.module, env) or ""
        )
        if definition is None:
            return []
        if isinstance(definition.node, ast.ClassDef):
            method = (
                self.source.method(definition.name, "__call__")
                if target.instance
                else None
            )
            if method is None:
                return []
            definition = method
        if definition.owner and self.source.abstract(definition):
            return list(self._implementations(definition))
        return [definition]

    def _call(
        self,
        definition: SourceDefinition,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
        receiver: str | None = None,
        type_arguments: tuple[str, ...] = (),
        transport: str | None = None,
        callables: _Callables = (),
        exact: bool = False,
    ) -> ExceptionFlow:
        iterated_generator = (iterated or self._managed(definition)) and is_generator(
            definition.node
        )
        called = self._traced(
            function,
            self.function(
                definition,
                stack,
                iterated=iterated_generator,
                receiver=receiver,
                type_arguments=type_arguments,
                dependency_transport=transport,
                callables=callables,
                exact=exact,
            ),
        )
        if (
            isinstance(definition.node, ast.AsyncFunctionDef)
            and not awaited
            and not iterated_generator
        ):
            called.defer()
        return called

    def _managed(self, definition: SourceDefinition) -> bool:
        node = definition.node
        return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any(
            self.source.resolve(
                decorator.func if isinstance(decorator, ast.Call) else decorator,
                definition.module,
            )
            in _CONTEXT_MANAGER_DECORATORS
            for decorator in node.decorator_list
        )

    def _context_type(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> str | None:
        awaited = isinstance(node, ast.Await)
        expression = node.value if isinstance(node, ast.Await) else node
        target = expression.func if isinstance(expression, ast.Call) else expression
        resolved = self.source.resolve(target, function.module, env)
        definition = self.source.definition(resolved or "")
        if definition is None:
            return self._called_type(expression, function, env, awaited=awaited)
        if isinstance(expression, ast.Call):
            if isinstance(definition.node, ast.ClassDef):
                called = self.source.infer(target, function.module, env).instance
                return None if called or awaited else definition.name
            if isinstance(definition.node, ast.AsyncFunctionDef) != awaited:
                return None
            if definition.node.returns and not is_generator(definition.node):
                returned = self.source.annotation(
                    definition.node.returns, definition.module
                )
                result = self.source.definition(returned or "")
                if result and isinstance(result.node, ast.ClassDef):
                    return result.name
        elif (
            isinstance(definition.node, ast.ClassDef)
            and self.source.key(expression) in env
        ):
            return definition.name
        return None

    def _called_type(
        self,
        expression: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        awaited: bool,
    ) -> str | None:
        if not isinstance(expression, ast.Call):
            return None
        value = self.source.infer(expression, function.module, env)
        if awaited:
            value = value.awaits or SymbolValue()
        result = self.source.definition(value.name) if value.instance else None
        if result is None or not isinstance(result.node, ast.ClassDef):
            return None
        return result.name

    def _constructed(
        self,
        value: SymbolValue,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        line: int,
    ) -> ExceptionFlow:
        definition = self.source.definition(value.name)
        assert definition is not None
        flow = self._construct(
            definition,
            function,
            stack,
            line=line,
            exact=value.exact or value.subclassed,
        )
        if not value.subclassed:
            return flow
        implementers = self.source.implementers(definition.name)
        for name in implementers:
            subclass = self.source.definitions[name]
            flow.extend(self._construct(subclass, function, stack, line=line))
        if not implementers and any(
            self.source.abstract(member) for member in self._members(definition)
        ):
            flow.add_unknown(
                UnknownValue(
                    f"abstract class without scanned implementation: {definition.name}",
                    function.name,
                    line,
                )
            )
        return flow

    def _members(self, definition: SourceDefinition) -> list[SourceDefinition]:
        assert isinstance(definition.node, ast.ClassDef)
        names = [
            f"{definition.name}.{member.name}"
            for member in definition.node.body
            if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        return [self.source.definitions[name] for name in names]

    def _construct(
        self,
        definition: SourceDefinition,
        function: SourceDefinition,
        stack: tuple[str, ...],
        *,
        line: int,
        exact: bool = True,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        lineage = self.source.lineage(definition.name)
        if lineage is None:
            flow.add_unknown(
                UnknownValue(
                    f"unresolved constructor: {definition.name}", function.name, line
                )
            )
            return flow
        classes, external = lineage
        node = definition.node
        assert isinstance(node, ast.ClassDef)
        changes = [
            decorator.func if isinstance(decorator, ast.Call) else decorator
            for decorator in node.decorator_list
        ]
        changes.extend(
            keyword.value for keyword in node.keywords if keyword.arg == "metaclass"
        )
        for change in changes:
            name = self.source.resolve(change, definition.module)
            if name is None or not self.source.external(name):
                flow.add_unknown(
                    UnknownValue(
                        "class decorators or metaclasses may change construction",
                        function.name,
                        line,
                    )
                )
                return flow
            external = True
        if not external and node.keywords:
            flow.add_unknown(
                UnknownValue(
                    "class decorators or metaclasses may change construction",
                    function.name,
                    line,
                )
            )
        for hook in ("__new__", "__init__"):
            member = next(
                (
                    self.source.definitions[f"{owner}.{hook}"]
                    for owner in classes
                    if f"{owner}.{hook}" in self.source.definitions
                ),
                None,
            )
            if member is not None:
                flow.extend(
                    self._traced(
                        function,
                        self.function(
                            member, stack, receiver=definition.name, exact=exact
                        ),
                    )
                )
        if external:
            flow.extend(
                self._hooks(definition.name, function, stack, library=True, exact=exact)
            )
        return flow

    def _hooks(
        self,
        owner: str,
        function: SourceDefinition,
        stack: tuple[str, ...],
        *,
        library: bool = False,
        exact: bool,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        lineage = self.source.lineage(owner)
        if lineage is None or not (library or lineage[1]):
            return flow
        classes = lineage[0]
        hooks = [
            member
            for hook in _LIBRARY_HOOKS
            if (member := self.source.method(owner, hook)) is not None
        ]
        for name in classes:
            owner_node = self.source.definitions[name].node
            assert isinstance(owner_node, ast.ClassDef)
            module = self.source.definitions[name].module
            hooks.extend(
                self.source.definitions[f"{name}.{member.name}"]
                for member in owner_node.body
                if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
                and any(
                    self.source.resolve(
                        item.func if isinstance(item, ast.Call) else item, module
                    )
                    not in _PLAIN_DECORATORS
                    for item in member.decorator_list
                )
            )
        for hook in dict.fromkeys(hooks):
            flow.extend(
                self._traced(
                    function, self.function(hook, stack, receiver=owner, exact=exact)
                )
            )
        return flow

    def _callback(  # noqa: C901, PLR0911 -- one branch per syntax form
        self,
        argument: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        stack: tuple[str, ...],
        use: ArgumentUse = ArgumentUse.KEPT,
        accepted: Sequence[SymbolValue] = (),
    ) -> ExceptionFlow:
        if isinstance(argument, ast.Starred):
            if use is ArgumentUse.CALLED:
                return ExceptionFlow(
                    unknowns=[_unresolved("callback", argument, function)]
                )
            argument = argument.value
        if isinstance(argument, ast.Lambda):
            lambda_env = dict(env)
            parameters = argument.args
            positional = [*parameters.posonlyargs, *parameters.args]
            for item in [
                *positional,
                *parameters.kwonlyargs,
                *filter(None, [parameters.vararg, parameters.kwarg]),
            ]:
                lambda_env[item.arg] = SymbolValue()
            for item, value in zip(positional, accepted, strict=False):
                lambda_env[item.arg] = value
            return self.expression(argument.body, function, lambda_env, stack=stack)
        alternatives = possible_values(argument)
        if use is ArgumentUse.CALLED:
            alternatives = alternatives or self._type_members(argument, function, env)
        if alternatives:
            flow = ExceptionFlow()
            for choice in alternatives:
                flow.extend(self._callback(choice, function, env, stack=stack, use=use))
            return flow
        inferred = self.source.infer(argument, function.module, env)
        name = inferred.name or self.source.resolve(argument, function.module, env)
        definition = self.source.definition(name or "")
        if definition is None or self.source.getter(definition):
            return self._unknown_callback(argument, function, env, use=use)
        value = replace(inferred, name=definition.name)
        line = argument.lineno
        if not isinstance(definition.node, ast.ClassDef):
            return self._function_callback(
                definition,
                value.receiver,
                function,
                stack=stack,
                line=line,
                exact=value.exact,
            )
        if value.instance:
            return self._instance_callback(value, function, stack=stack, line=line)
        return self._class_argument(value, function, stack=stack, use=use, line=line)

    def _type_members(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> list[ast.expr]:
        members = union_members(node)
        if len(members) > 1:
            return members
        if not isinstance(node, ast.Subscript):
            return []
        generic = self.source.infer(node.value, function.module, env)
        if generic.instance or not generic.name:
            return []
        return [node.value, *subscript_items(node)]

    def _function_callback(
        self,
        definition: SourceDefinition,
        receiver: str | None,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        line: int,
        exact: bool,
    ) -> ExceptionFlow:
        if definition.owner and self.source.abstract(definition):
            implementations = self._implementations(definition)
            if not implementations and not self._library_port(definition):
                return ExceptionFlow(
                    unknowns=[
                        UnknownValue(
                            "abstract method without scanned implementation: "
                            f"{definition.name}",
                            function.name,
                            line,
                        )
                    ]
                )
            flow = ExceptionFlow()
            for implementation, owner in implementations.items():
                flow.extend(
                    self._traced(
                        function,
                        self.function(
                            implementation,
                            stack,
                            iterated=is_generator(implementation.node),
                            receiver=owner,
                        ),
                    )
                )
            return flow
        return self._traced(
            function,
            self.function(
                definition,
                stack,
                iterated=is_generator(definition.node),
                receiver=receiver,
                exact=exact,
            ),
        )

    def _instance_callback(
        self,
        value: SymbolValue,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        line: int,
    ) -> ExceptionFlow:
        method = self.source.method(value.name, "__call__")
        if method is None:
            return ExceptionFlow()
        if self.source.abstract(method):
            return ExceptionFlow(
                unknowns=[
                    UnknownValue("unresolved application callback", function.name, line)
                ]
            )
        return self._traced(
            function,
            self.function(method, stack, receiver=value.name, exact=value.exact),
        )

    def _unknown_callback(
        self,
        argument: ast.expr,
        function: SourceDefinition,
        env: SymbolEnvironment,
        *,
        use: ArgumentUse,
    ) -> ExceptionFlow:
        callback = isinstance(
            argument, ast.Name | ast.Attribute | ast.Call | ast.Subscript
        )
        if (
            use is not ArgumentUse.CALLED
            or not callback
            or self.source.library_callable(argument, function.module, env)
        ):
            return ExceptionFlow()
        if isinstance(argument, ast.Attribute):
            owner = self._receiver_class(argument.value, function, env)
            if owner is None:
                candidates = self.source.candidates(argument.attr)
                if not candidates:
                    return ExceptionFlow()
                message = _unknown_receiver(
                    f"callback {ast.unparse(argument)}", argument.value, candidates
                )
                return ExceptionFlow(
                    unknowns=[UnknownValue(message, function.name, argument.lineno)]
                )
            if not self._unresolved_member(owner, argument.attr):
                return ExceptionFlow()
        return ExceptionFlow(unknowns=[_unresolved("callback", argument, function)])

    def _receiver_class(
        self, node: ast.expr, function: SourceDefinition, env: SymbolEnvironment
    ) -> str | None:
        value = self.source.infer(node, function.module, env)
        for name in (value.name, self.source.resolve(node, function.module, env)):
            definition = self.source.definition(name or "")
            if definition is not None and isinstance(definition.node, ast.ClassDef):
                return definition.name
        return None

    def _unresolved_member(self, owner: str, name: str) -> bool:
        if self.source.method(owner, name) is not None:
            return True
        lineage = self.source.lineage(owner)
        if lineage is None:
            return True
        return not (lineage[1] or hasattr(type, name)) and bool(
            self.source.candidates(name)
        )

    def _class_argument(
        self,
        value: SymbolValue,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        use: ArgumentUse,
        line: int,
    ) -> ExceptionFlow:
        if use is ArgumentUse.KEPT:
            return ExceptionFlow()
        constructed = self._constructed(value, function, stack=stack, line=line)
        if use is ArgumentUse.CALLED or not self._reportable(constructed):
            return constructed
        return ExceptionFlow(
            unknowns=[
                UnknownValue(
                    f"unknown whether the call constructs {value.name}",
                    function.name,
                    line,
                )
            ]
        )

    def _reportable(self, flow: ExceptionFlow) -> bool:
        return bool(flow.unknowns) or any(
            not escape.exception.startswith("builtins.")
            and not self.source.framework_exception(escape.exception)
            for escape in flow.escapes
        )

    def _traced(
        self, function: SourceDefinition, called: ExceptionFlow
    ) -> ExceptionFlow:
        escapes = [
            replace(item, trace=(function.name, *item.trace)) for item in called.escapes
        ]
        return ExceptionFlow(escapes, list(called.unknowns))

    def _dispatch(
        self,
        node: ast.Call,
        port: SourceDefinition,
        function: SourceDefinition,
        *,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        candidates = self._implementations(port)
        provided = (
            self.source.provided(port.owner or "")
            if not candidates and port.node.name == "__call__"
            else None
        )
        followed = (
            self._follow(
                provided,
                function=function,
                stack=stack,
                awaited=awaited,
                iterated=iterated,
            )
            if provided is not None
            else None
        )
        if followed is not None:
            return followed
        if not candidates and not self._library_port(port):
            flow.add_unknown(
                UnknownValue(
                    f"abstract method without scanned implementation: {port.name}",
                    function.name,
                    node.lineno,
                )
            )
        for candidate, implementation in candidates.items():
            flow.extend(
                self._call(
                    candidate,
                    function,
                    stack=stack,
                    awaited=awaited,
                    iterated=iterated,
                    receiver=implementation,
                )
            )
        return flow

    def _transport(
        self,
        node: ast.Call,
        callee: SourceDefinition,
        function: SourceDefinition,
        *,
        env: SymbolEnvironment,
    ) -> str | None:
        for argument in [*node.args, *(item.value for item in node.keywords)]:
            value = self.source.infer(argument, function.module, env)
            if self.source.http_request(value) and self.source.http_connection(
                callee, node, argument
            ):
                return "http"
        return None

    def _callables(
        self,
        node: ast.Call,
        callee: SourceDefinition,
        function: SourceDefinition,
        *,
        env: SymbolEnvironment,
    ) -> _Callables:
        parameters = self.source.parameters(callee, node)
        result: dict[str, SymbolValue] = {}
        for argument in [*node.args, *(item.value for item in node.keywords)]:
            parameter = parameters.get(id(argument))
            value = self._callable(argument, function.module, env)
            if parameter is not None and value is not None:
                result[parameter.arg] = value
        return tuple(sorted(result.items(), key=lambda item: item[0]))

    def _held(
        self,
        node: ast.Call,
        owner: str,
        *,
        function: SourceDefinition,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow | None:
        assert isinstance(node.func, ast.Attribute)
        sources = self.source.attribute_sources(owner, node.func.attr)
        if sources is None:
            return None
        return self._follow(
            sources,
            function=function,
            stack=stack,
            awaited=awaited,
            iterated=iterated,
        )

    def _follow(  # noqa: C901 -- one branch per syntax form
        self,
        sources: Iterable[ValueSource],
        *,
        function: SourceDefinition,
        stack: tuple[str, ...],
        awaited: bool,
        iterated: bool,
    ) -> ExceptionFlow | None:
        flow = ExceptionFlow()
        pending = list(sources)
        if not pending:
            return None
        seen: set[int] = set()
        while pending:
            site, module, expression = pending.pop()
            if id(expression) in seen:
                continue
            seen.add(id(expression))
            env = self._site_environment(site)
            if isinstance(expression, ast.Lambda):
                if site is None:
                    return None
                flow.extend(self._callback(expression, site, env, stack=stack))
                continue
            if site is not None and isinstance(expression, ast.Name):
                forwarded = self._forwarded(site, expression.id)
                if forwarded == []:
                    return None
                if forwarded is not None:
                    pending.extend(forwarded)
                    continue
            value = self._callable(expression, module, env)
            definition = self.source.definition(value.name if value else "")
            if (
                value is not None
                and definition is not None
                and isinstance(definition.node, ast.ClassDef)
            ):
                flow.extend(
                    self._constructed(
                        value, function, stack=stack, line=expression.lineno
                    )
                )
            elif value is not None and definition is not None:
                if site is not None and any(
                    statement is definition.node
                    for statement in nested_statements(site.node.body)
                ):
                    self._capture(
                        definition.name, self._closures.get(definition.name, env)
                    )
                flow.extend(
                    self._call(
                        definition,
                        function,
                        stack=stack,
                        awaited=awaited,
                        iterated=iterated,
                        receiver=value.receiver,
                        exact=value.exact,
                    )
                )
            elif not self.source.library_callable(expression, module, env):
                return None
        return flow

    def _forwarded(self, site: SourceDefinition, name: str) -> list[ValueSource] | None:
        node = site.node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return None
        if self.source.provider_method(site):
            provided = self.source.injected_argument(site, name)
            return list(provided) if provided is not None else None
        return self.source.parameter_sources(site, name)

    def _site_environment(self, site: SourceDefinition | None) -> SymbolEnvironment:
        if site is None or not isinstance(
            site.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            return {}
        env = {
            **self._closure(site),
            **self.source.environment(site),
        }
        defined: dict[str, list[SourceDefinition]] = {}
        for node in nested_statements(site.node.body):
            local = self.source.local_definition(node)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and local:
                defined.setdefault(node.name, []).append(local)
        for name, found in defined.items():
            direct = [item for item in found if item.node in site.node.body]
            if direct or len(found) == 1:
                env[name] = SymbolValue((direct or found)[-1].name)
        return env

    def _lambdas(
        self,
        node: ast.Call,
        callee: SourceDefinition,
        function: SourceDefinition,
        *,
        env: SymbolEnvironment,
        stack: tuple[str, ...],
    ) -> ExceptionFlow:
        flow = ExceptionFlow()
        parameters = self.source.parameters(callee, node)
        for argument in [*node.args, *(item.value for item in node.keywords)]:
            if not isinstance(argument, ast.Lambda):
                continue
            parameter = parameters.get(id(argument))
            accepted = (
                self.source.callable_parameters(parameter.annotation, callee.module)
                if parameter is not None and parameter.annotation is not None
                else []
            )
            flow.extend(
                self._callback(argument, function, env, stack=stack, accepted=accepted)
            )
        return flow

    def _callable(
        self, node: ast.expr, module: str, env: SymbolEnvironment
    ) -> SymbolValue | None:
        match node:
            case ast.Lambda():
                return SymbolValue(LIBRARY_VALUE, instance=True)
            case ast.Call(func=func, args=[first, *_]) if (
                self.source.resolve(func, module, env) == "functools.partial"
            ):
                return self._callable(first, module, env)
        value = self.source.infer(node, module, env)
        definition = self.source.definition(value.name)
        if value.instance or definition is None:
            library = (
                not value.instance
                and definition is None
                and self.source.library_callable(node, module, env)
            )
            return SymbolValue(LIBRARY_VALUE, instance=True) if library else None
        return value

    def _implementations(self, port: SourceDefinition) -> dict[SourceDefinition, str]:
        assert port.owner is not None
        assert isinstance(port.node, ast.FunctionDef | ast.AsyncFunctionDef)
        candidates: dict[SourceDefinition, str] = {}
        for implementation in self._implementing_classes(port.owner):
            method = self.source.method(implementation, port.node.name)
            if method is not None and not self.source.abstract(method):
                candidates.setdefault(method, implementation)
        return candidates

    def _implementing_classes(self, owner: str) -> list[str]:
        bound = self.source.implementations(owner)
        classes = [
            item
            for item in bound
            if item is not None and item in self.source.definitions
        ]
        if None in bound or not bound:
            classes.extend(self.source.implementers(owner))
        return list(dict.fromkeys(classes))

    def _library_port(self, port: SourceDefinition) -> bool:
        bound = self.source.implementations(port.owner or "")
        return bool(bound) and all(
            item is not None and self.source.library(item) for item in bound
        )

    def _invalidate(self, node: ast.AST, env: SymbolEnvironment) -> None:
        for child in ast.walk(node):
            if isinstance(child, ast.Name | ast.Attribute) and isinstance(
                child.ctx, ast.Store
            ):
                env[self.source.key(child)] = SymbolValue()

    def _recalled(self, key: _SummaryKey) -> _Summary | None:
        result = self.source.recalled(key)
        if result is None:
            return None
        assert isinstance(result.value, _Summary)
        self._summaries[key] = result.value
        self._closures.update(result.value.closures)
        return result.value

    def _store(self, key: _SummaryKey, summary: _Summary) -> None:
        complete = not any(
            isinstance(item, ProjectFact) and item.topic == Topic.CLOSURE
            for item in summary.inputs
        )
        if complete:
            self.source.remember(key, Result(summary.inputs, summary))

    def _closure(self, function: SourceDefinition) -> SymbolEnvironment:
        if function.enclosing is not None or function.name in self._closures:
            fact = ProjectFact(Topic.CLOSURE, function.name)
            self.source.record_usage({fact})
        return self._closures.get(function.name, {})

    def _capture(self, name: str, env: SymbolEnvironment) -> None:
        self._closures[name] = env
        if self._captured:
            self._captured[-1][name] = env


WEBSOCKET_METHOD = "method"
MESSAGE_STREAM = "stream"
WEBSOCKET_OPERATIONS = "ws"
MCP_OPERATIONS = "mcp"
_ROUTER_OPERATIONS = {
    MESSAGE_STREAM: WEBSOCKET_OPERATIONS,
    "tool": MCP_OPERATIONS,
    "resource": MCP_OPERATIONS,
    "prompt": MCP_OPERATIONS,
}


def _operation_decorator(decorator: ast.expr) -> bool:
    if isinstance(decorator, ast.Attribute):
        return decorator.attr == WEBSOCKET_METHOD
    return (
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in {*HTTP_ROUTE_METHODS, WEBSOCKET_METHOD}
    )


def _widened(value: SymbolValue | None) -> SymbolValue | None:
    return value.widened() if value is not None else None


def _declared_callable(value: SymbolValue, declared: SymbolValue | None) -> SymbolValue:
    if declared is None or declared.returns is None:
        return value
    return replace(value, returns=declared.returns)


def _unresolved(
    kind: str, target: ast.expr, function: SourceDefinition
) -> UnknownValue:
    return UnknownValue(
        f"unresolved {kind}: {ast.unparse(target)}", function.name, target.lineno
    )


def _unknown_receiver(
    subject: str, receiver: ast.expr, candidates: Iterable[str]
) -> str:
    names = list(dict.fromkeys(candidates))
    owners = list(dict.fromkeys(name.rpartition(".")[0] for name in names))
    shown = ", ".join(names[:_SHOWN_CANDIDATES])
    if len(names) > _SHOWN_CANDIDATES:
        shown += f" and {len(names) - _SHOWN_CANDIDATES} more"
    repair = "annotate the receiver"
    if not is_dotted(receiver):
        owner = owners[0].rpartition(".")[2] if len(owners) == 1 else "Type"
        repair = f"assign it first: value: {owner} = {_outline(receiver)}"
    problem = "unresolved" if len(owners) == 1 else "ambiguous"
    noun = "candidate" if len(names) == 1 else "candidates"
    return f"{problem} {subject}: {noun} {shown}; {repair}"


def _outline(node: ast.expr) -> str:
    match node:
        case ast.Await(value=value):
            return f"await {_outline(value)}"
        case ast.Call(func=func, args=args, keywords=keywords):
            return f"{ast.unparse(func)}({'...' if args or keywords else ''})"
    return ast.unparse(node)


def _accepts(definition: SourceDefinition, node: ast.Call, *, bound: bool) -> bool:
    callee = definition.node
    if not isinstance(callee, ast.FunctionDef | ast.AsyncFunctionDef):
        return True
    if any(isinstance(item, ast.Starred) for item in node.args) or any(
        item.arg is None for item in node.keywords
    ):
        return True
    arguments = callee.args
    positional = [*arguments.posonlyargs, *arguments.args]
    only = len(arguments.posonlyargs)
    if bound and positional:
        positional, only = positional[1:], max(only - 1, 0)
    if len(node.args) > len(positional) and arguments.vararg is None:
        return False
    filled = {item.arg for item in positional[: len(node.args)]}
    named = {item.arg for item in [*positional[only:], *arguments.kwonlyargs]}
    for keyword in node.keywords:
        assert keyword.arg is not None
        if keyword.arg in filled or (
            keyword.arg not in named and arguments.kwarg is None
        ):
            return False
        filled.add(keyword.arg)
    defaults = len(arguments.defaults)
    required = [
        *(item.arg for item in positional[: len(positional) - defaults]),
        *(
            item.arg
            for item, default in zip(
                arguments.kwonlyargs, arguments.kw_defaults, strict=True
            )
            if default is None
        ),
    ]
    return all(name in filled for name in required)


class _Scope(NamedTuple):
    stack: tuple[str, ...]
    reraised: tuple[_Escape, ...] | None
    reraised_name: str | None
    iterated: set[ast.expr]


type _Callables = tuple[tuple[str, SymbolValue], ...]


class _Signature(NamedTuple):
    exception: str
    deferred: bool
    frames: frozenset[str]


class _SummaryKey(NamedTuple):
    function: str
    iterated: bool
    receiver: str | None
    type_arguments: tuple[str, ...]
    dependency_transport: str | None
    callables: _Callables
    entry: bool
    exact: bool
    captured: frozenset[str]

    @property
    def frame(self) -> str:
        exact = self.exact or self.captured
        return f"{self.function} (exact)" if exact else self.function


class _Summary(NamedTuple):
    escapes: tuple[_Escape, ...]
    unknowns: tuple[UnknownValue, ...]
    inputs: frozenset[Input]
    closures: Mapping[str, SymbolEnvironment]
