import ast
from collections.abc import Iterator

_BRANCHES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.TryStar,
    ast.With,
    ast.AsyncWith,
    ast.Match,
    ast.IfExp,
    ast.BoolOp,
    ast.Lambda,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)
_ACTIONS = (*_BRANCHES, ast.Call, ast.Await, ast.Return, ast.Raise, ast.Assert)
_ADDITIONS = {
    "list": {"append"},
    "bytes": {"+="},
    "bytearray": {"extend", "+="},
}
_MUTATORS = {"append", "clear", "extend", "insert", "pop", "remove", "reverse"}


def only_joined(body: list[ast.stmt], stream: str) -> bool:
    if len(_names(body, stream)) != 1:
        return False
    match _first_action(body):
        case (
            ast.ListComp(
                elt=ast.Name(id=chunk),
                generators=[
                    ast.comprehension(
                        target=ast.Name(id=target), iter=ast.Name(id=source), ifs=[]
                    )
                ],
            ) as chunks
        ):
            return source == stream and chunk == target and _collected(body, chunks)
        case ast.AsyncFor(
            target=ast.Name(id=chunk), iter=ast.Name(id=source), body=[step], orelse=[]
        ):
            return source == stream and _accumulated(body, chunk, step)
    return False


def _first_action(body: list[ast.stmt]) -> ast.AST | None:
    for statement in body:
        for node in _evaluated(statement):
            if isinstance(node, _ACTIONS) and not _empty_buffer(node):
                return node
    return None


def _evaluated(node: ast.AST) -> Iterator[ast.AST]:
    if not isinstance(node, _BRANCHES):
        for child in ast.iter_child_nodes(node):
            yield from _evaluated(child)
    yield node


def _empty_buffer(node: ast.AST) -> str:
    match node:
        case ast.List(elts=[]):
            return "list"
        case ast.Constant(value=b""):
            return "bytes"
        case ast.Call(func=ast.Name(id=name), args=[], keywords=[]) if (
            name in _ADDITIONS
        ):
            return name
    return ""


def _collected(body: list[ast.stmt], chunks: ast.ListComp) -> bool:
    for name, value in _assignments(body):
        if value is chunks:
            return len(_names(body, name)) == 2 and _joined_once(body, name)
    return any(argument is chunks for argument in _joined(body))


def _accumulated(body: list[ast.stmt], chunk: str, step: ast.stmt) -> bool:
    match step:
        case ast.Expr(
            value=ast.Call(
                func=ast.Attribute(value=ast.Name(id=buffer), attr=addition),
                args=[ast.Name(id=added)],
                keywords=[],
            )
        ):
            stores = 1
        case ast.AugAssign(
            target=ast.Name(id=buffer), op=ast.Add(), value=ast.Name(id=added)
        ):
            addition, stores = "+=", 2
        case _:
            return False
    kinds = [
        _empty_buffer(value) for name, value in _assignments(body) if name == buffer
    ]
    if (
        added != chunk
        or len(_names(body, chunk)) != 2
        or len(kinds) != 1
        or addition not in _ADDITIONS.get(kinds[0], ())
    ):
        return False
    names = _names(body, buffer)
    if kinds[0] == "list":
        return len(names) == 3 and _joined_once(body, buffer)
    written = [name for name in names if not isinstance(name.ctx, ast.Load)]
    return len(written) == stores and not _mutated(body, buffer, besides=step)


def _mutated(body: list[ast.stmt], buffer: str, *, besides: ast.stmt) -> bool:
    permitted = set(ast.walk(besides))
    for node in _nodes(body):
        match node:
            case ast.Attribute(value=ast.Name(id=name), attr=method) if (
                name == buffer and method in _MUTATORS and node not in permitted
            ):
                return True
            case ast.Subscript(
                value=ast.Name(id=name), ctx=ast.Store() | ast.Del()
            ) if name == buffer:
                return True
    return False


def _joined_once(body: list[ast.stmt], name: str) -> bool:
    return (
        sum(
            isinstance(argument, ast.Name) and argument.id == name
            for argument in _joined(body)
        )
        == 1
    )


def _joined(body: list[ast.stmt]) -> Iterator[ast.expr]:
    for node in _nodes(body):
        match node:
            case ast.Call(
                func=ast.Attribute(value=ast.Constant(value=b""), attr="join"),
                args=[argument],
                keywords=[],
            ):
                yield argument


def _assignments(body: list[ast.stmt]) -> Iterator[tuple[str, ast.expr]]:
    for statement in body:
        match statement:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ):
                yield name, value


def _names(body: list[ast.stmt], name: str) -> list[ast.Name]:
    return [
        node for node in _nodes(body) if isinstance(node, ast.Name) and node.id == name
    ]


def _nodes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    for statement in body:
        yield from ast.walk(statement)
