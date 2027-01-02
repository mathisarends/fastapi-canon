import ast
from collections import Counter, deque
from collections.abc import Iterable, Iterator, Sequence

type FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef
HTTP_ROUTE_METHODS = frozenset(
    {
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
        "trace",
        "api_route",
    }
)
_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


def imported_statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    for node in body:
        match node:
            case ast.If(
                test=ast.Compare(
                    left=ast.Name(id="__name__"),
                    ops=[ast.Eq()],
                    comparators=[ast.Constant(value="__main__")],
                )
            ):
                yield from node.orelse
            case _:
                yield node


def mounts_router(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute) and node.func.attr == "include_router"
    ) or any(
        item.arg in {"router_factory", "routers", "include"} for item in node.keywords
    )


def is_dotted(node: ast.expr) -> bool:
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def has_parameters(args: ast.arguments) -> bool:
    named = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    return bool(named or args.vararg or args.kwarg)


def is_homogeneous(arguments: Sequence[ast.expr]) -> bool:
    return len({ast.unparse(item) for item in arguments} - {"..."}) == 1


def has_two_arguments(node: ast.Call) -> bool:
    return len(node.args) == 2 and not node.keywords


def is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def parameter_defaults(arguments: ast.arguments) -> dict[str, ast.expr]:
    positional = [item.arg for item in [*arguments.posonlyargs, *arguments.args]]
    defaults = dict(
        zip(
            positional[len(positional) - len(arguments.defaults) :],
            arguments.defaults,
            strict=True,
        )
    )
    defaults.update(
        (item.arg, default)
        for item, default in zip(
            arguments.kwonlyargs, arguments.kw_defaults, strict=True
        )
        if default is not None
    )
    return defaults


def walk_executed(body: list[ast.stmt]) -> Iterator[ast.AST]:
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            pending.extend(ast.iter_child_nodes(node))


def scope_nodes(statement: ast.stmt) -> Iterator[ast.AST]:
    pending: list[ast.AST] = [statement]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            pending.extend(node.decorator_list)
            pending.extend(node.args.defaults)
            pending.extend(item for item in node.args.kw_defaults if item)
            continue
        pending.extend(ast.iter_child_nodes(node))


def reference_positions(node: ast.AST) -> Iterator[ast.AST]:  # noqa: C901 -- one branch per syntax form
    match node:
        case ast.Call(func=func):
            yield func
            if (
                isinstance(func, ast.Name)
                and func.id in {"isinstance", "issubclass"}
                and len(node.args) == 2
            ):
                yield from ast.walk(node.args[1])
        case ast.arg(annotation=annotation) if annotation is not None:
            yield from ast.walk(annotation)
        case ast.FunctionDef() | ast.AsyncFunctionDef() if node.returns is not None:
            yield from ast.walk(node.returns)
        case ast.AnnAssign(annotation=annotation):
            yield from ast.walk(annotation)
        case ast.ExceptHandler(type=handled) if handled is not None:
            yield from ast.walk(handled)
        case ast.ClassDef(bases=bases, keywords=keywords):
            for item in [*bases, *(keyword.value for keyword in keywords)]:
                yield from ast.walk(item)
        case ast.Attribute(value=value, ctx=ast.Load()):
            yield value
        case ast.Raise(exc=raised) if raised is not None:
            yield raised
        case ast.MatchClass(cls=matched):
            yield matched


def skips_constructor(node: ast.expr | None) -> bool:
    value = keyword_value(node, "init") if isinstance(node, ast.Call) else None
    return isinstance(value, ast.Constant) and value.value is False


def keyword_value(node: ast.Call, name: str) -> ast.expr | None:
    return next((item.value for item in node.keywords if item.arg == name), None)


def nested_statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    for statement in body:
        yield statement
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        for attribute in ("body", "orelse", "finalbody", "handlers", "cases"):
            for child in getattr(statement, attribute, ()):
                if isinstance(child, ast.stmt):
                    yield from nested_statements([child])
                else:
                    yield from nested_statements(child.body)


def stores(node: ast.AST) -> Iterator[tuple[ast.Name | ast.Attribute, bool]]:
    pending: list[tuple[ast.AST, bool]] = [(node, False)]
    while pending:
        current, scoped = pending.pop()
        if isinstance(current, ast.Name | ast.Attribute) and isinstance(
            current.ctx, ast.Store
        ):
            yield current, scoped
        scoped = scoped or isinstance(current, _SCOPES)
        pending.extend((child, scoped) for child in ast.iter_child_nodes(current))


def own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(
            child
            for child in ast.iter_child_nodes(current)
            if not isinstance(child, ast.stmt)
        )


def attribute_stores(
    method: ast.FunctionDef | ast.AsyncFunctionDef, name: str
) -> Iterator[ast.stmt]:
    receiver = [*method.args.posonlyargs, *method.args.args][:1]
    if not receiver:
        return
    for statement in ast.walk(method):
        if isinstance(statement, ast.Assign | ast.AnnAssign | ast.AugAssign) and (
            name in assigned_names(statement, receiver[0].arg)
            or name in unpacked_names(statement, receiver[0].arg)
        ):
            yield statement


def iterated_bindings(
    body: list[ast.stmt], *, entered: ast.withitem | None = None
) -> set[ast.expr]:
    pending: set[str] = set()
    iterated: set[ast.expr] = set()
    for node in reversed(body):
        if pending:
            if isinstance(node, ast.Return | ast.Raise | ast.Break | ast.Continue):
                pending.clear()
                continue
            if (
                isinstance(node, ast.Assign | ast.AnnAssign)
                and node.value is not None
                and pending.intersection(assigned_names(node, None))
            ):
                iterated.add(node.value)
            pending.difference_update(
                item.id for item in ast.walk(node) if isinstance(item, ast.Name)
            )
        if isinstance(node, ast.For | ast.AsyncFor) and isinstance(node.iter, ast.Name):
            pending.add(node.iter.id)
    if (
        entered is not None
        and isinstance(entered.optional_vars, ast.Name)
        and entered.optional_vars.id in pending
    ):
        iterated.add(entered.context_expr)
    return iterated


def stored_value(statement: ast.stmt, receiver: str, name: str) -> ast.expr | None:
    if not isinstance(statement, ast.Assign | ast.AnnAssign):
        return None
    if name in assigned_names(statement, receiver):
        return statement.value
    values = statement.value
    if not isinstance(statement, ast.Assign) or not isinstance(
        values, ast.Tuple | ast.List
    ):
        return None
    paired: list[ast.expr] = []
    for target in statement.targets:
        if not isinstance(target, ast.Tuple | ast.List) or (
            len(target.elts) != len(values.elts)
            or any(
                isinstance(item, ast.Starred) for item in (*target.elts, *values.elts)
            )
        ):
            continue
        paired.extend(
            value
            for element, value in zip(target.elts, values.elts, strict=True)
            if stored_name(element, receiver) == name
        )
    return paired[0] if len(paired) == 1 else None


def unpacked_names(statement: ast.stmt, receiver: str | None) -> list[str]:
    if not isinstance(statement, ast.Assign):
        return []
    names: list[str] = []
    for target in statement.targets:
        if isinstance(target, ast.Tuple | ast.List):
            names.extend(_stored_names(_unpacked_targets(target), receiver))
    return names


def attribute_writes(owner: ast.ClassDef) -> Counter[str]:
    writes: Counter[str] = Counter()
    for member in owner.body:
        if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
            writes[member.name] += 1
        elif not isinstance(member, ast.AnnAssign) or member.value is not None:
            writes.update(assigned_names(member, None))
    for node in ast.walk(owner):
        match node:
            case ast.AnnAssign(target=ast.Attribute(attr=name), value=None):
                writes[name] -= 1
            case ast.Attribute(attr=name, ctx=ast.Store()):
                writes[name] += 1
            case ast.Call(
                func=ast.Name(id="setattr") | ast.Attribute(attr="__setattr__"),
                args=[*_, ast.Constant(value=str(name)), _],
            ):
                writes[name] += 1
    return writes


def assigned_names(statement: ast.stmt, receiver: str | None) -> list[str]:
    targets: list[ast.expr]
    match statement:
        case ast.AnnAssign(target=annotated):
            targets = [annotated]
        case ast.Assign():
            targets = statement.targets
        case _:
            return []
    return _stored_names(targets, receiver)


def _stored_names(targets: Iterable[ast.expr], receiver: str | None) -> list[str]:
    names = [stored_name(target, receiver) for target in targets]
    return [name for name in names if name is not None]


def stored_name(target: ast.expr, receiver: str | None) -> str | None:
    match target:
        case ast.Name(id=name) if receiver is None:
            return name
        case ast.Attribute(value=ast.Name(id=owner), attr=name) if owner == receiver:
            return name
    return None


def _unpacked_targets(target: ast.expr) -> Iterator[ast.expr]:
    match target:
        case ast.Tuple(elts=elements) | ast.List(elts=elements):
            for element in elements:
                yield from _unpacked_targets(element)
        case ast.Starred(value=value):
            yield from _unpacked_targets(value)
        case _:
            yield target


def parsed_annotation(node: ast.expr) -> ast.expr | None:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return node
    try:
        return ast.parse(node.value, mode="eval").body
    except SyntaxError:
        return None


def subscript_items(node: ast.Subscript) -> list[ast.expr]:
    return node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]


def union_members(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return [*union_members(node.left), *union_members(node.right)]
    return [node]


def extended_names(tree: ast.AST) -> frozenset[str]:
    names = set()
    for node in ast.walk(tree):
        match node:
            case (
                ast.Subscript(value=ast.Name(id=name), ctx=ast.Store())
                | ast.AugAssign(target=ast.Name(id=name))
                | ast.Call(
                    func=ast.Attribute(
                        value=ast.Name(id=name), attr="setdefault" | "update"
                    )
                )
            ):
                names.add(name)
    return frozenset(names)


def global_names(tree: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Global | ast.Nonlocal):
            names.update(node.names)
    return frozenset(names)


def reassigned_names(tree: ast.AST) -> frozenset[str]:
    written = Counter(ast.unparse(item) for item, _ in stores(tree))
    return frozenset(name for name, count in written.items() if count > 1)


def rebound_names(tree: ast.Module) -> frozenset[str]:
    written: Counter[str] = Counter()
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        match node:
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                written[node.name] += 1
                continue
            case ast.Import() | ast.ImportFrom():
                names = {item.asname or item.name for item in node.names}
                written.update(names)
            case ast.Name(id=name, ctx=ast.Store()):
                written[name] += 1
        pending.extend(ast.iter_child_nodes(node))
    return frozenset(name for name, count in written.items() if count > 1)


def possible_values(node: ast.expr) -> list[ast.expr]:
    match node:
        case ast.IfExp(body=body, orelse=orelse):
            return [body, orelse]
        case ast.BoolOp(values=values):
            return values
        case ast.NamedExpr(value=value):
            return [value]
    return []


def walk_scopes(tree: ast.AST) -> Iterator[tuple[ast.AST, ast.AST | None]]:
    pending: deque[tuple[ast.AST, ast.AST | None]] = deque([(tree, None)])
    while pending:
        node, owner = pending.popleft()
        yield node, owner
        if isinstance(node, (ast.Name, ast.Constant, ast.alias)):
            continue
        if owner is None and isinstance(node, _SCOPES):
            owner = node
        for field in node._fields:
            value = getattr(node, field, None)
            match value:
                case ast.AST():
                    pending.append((value, owner))
                case list():
                    for child in value:
                        if isinstance(child, ast.AST):
                            pending.append((child, owner))


def local_bindings(owner: ast.AST) -> dict[str, list[ast.expr | None]]:
    values: dict[int, ast.expr] = {}
    bindings: dict[str, list[ast.expr | None]] = {}
    for node in ast.walk(owner):
        match node:
            case ast.Assign():
                values.update((id(target), node.value) for target in node.targets)
            case ast.AnnAssign(value=ast.expr() as value):
                values[id(node.target)] = value
            case ast.Name(id=name, ctx=ast.Store()):
                bindings.setdefault(name, []).append(values.get(id(node)))
            case ast.arg(arg=name):
                bindings.setdefault(name, []).append(None)
            case (
                ast.FunctionDef(name=name)
                | ast.AsyncFunctionDef(name=name)
                | ast.ClassDef(name=name)
            ) if node is not owner:
                bindings.setdefault(name, []).append(None)
            case ast.alias():
                imported = node.asname or node.name.partition(".")[0]
                bindings.setdefault(imported, []).append(None)
    return bindings


def bound_value(
    node: ast.expr | None, bindings: dict[str, list[ast.expr | None]]
) -> ast.expr | None:
    if isinstance(node, ast.Name) and node.id in bindings:
        values = bindings[node.id]
        return values[0] if len(values) == 1 else None
    return node


def is_super_call(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "super"
    )


def pattern_names(pattern: ast.pattern) -> list[str]:
    names: list[str] = []
    for child in ast.walk(pattern):
        match child:
            case ast.MatchAs(name=str(name)) | ast.MatchStar(name=str(name)):
                names.append(name)
            case ast.MatchMapping(rest=str(name)):
                names.append(name)
    return names


def class_captures(pattern: ast.pattern) -> dict[str, ast.expr]:
    captures: dict[str, ast.expr] = {}
    pending = [pattern]
    while pending:
        child = pending.pop()
        if isinstance(child, ast.MatchOr):
            continue
        matched = matched_class(child)
        if isinstance(child, ast.MatchAs) and child.name and matched is not None:
            captures[child.name] = matched
        pending.extend(
            item
            for item in ast.iter_child_nodes(child)
            if isinstance(item, ast.pattern)
        )
    return captures


def matched_class(pattern: ast.pattern) -> ast.expr | None:
    match pattern:
        case (
            ast.MatchClass(cls=matched)
            | ast.MatchAs(pattern=ast.MatchClass(cls=matched))
        ):
            return matched
    return None


def always_raises(node: ast.AST) -> bool:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        for statement in node.body:
            match statement:
                case ast.Raise():
                    return True
                case ast.Expr() | ast.Assign() | ast.AnnAssign() | ast.Pass():
                    continue
                case _:
                    return False
    return False


def returns_receiver(node: FunctionNode) -> bool:
    receiver = [*node.args.posonlyargs, *node.args.args][:1]
    returns = [
        child for child in executed_nodes(node.body) if isinstance(child, ast.Return)
    ]
    return bool(receiver and returns) and all(
        isinstance(item.value, ast.Name) and item.value.id == receiver[0].arg
        for item in returns
    )


def exit_suppression(node: ast.AST) -> bool | None:  # noqa: PLR0911 -- one branch per syntax form
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return None
    returns = [
        child for child in executed_nodes(node.body) if isinstance(child, ast.Return)
    ]
    if not returns:
        return False
    if len(returns) != 1 or returns[0] not in node.body:
        return None
    value = returns[0].value
    if value is None:
        return False
    if isinstance(value, ast.Constant):
        if value.value is None or value.value is False:
            return False
        if value.value is True:
            return True
    return None


def is_generator(node: ast.AST) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any(
        isinstance(child, ast.Yield | ast.YieldFrom)
        for child in executed_nodes(node.body)
    )


def exits(body: list[ast.stmt]) -> bool:
    return any(
        isinstance(statement, ast.Return | ast.Raise | ast.Continue | ast.Break)
        for statement in body
    )


def executed_nodes(body: list[ast.stmt]) -> list[ast.AST]:
    result: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        if isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            return
        result.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child)

    for node in body:
        visit(node)
    return result
