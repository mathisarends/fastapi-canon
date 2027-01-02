import ast
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from .inventory import GATES, Module, Problem
from .source import SourceIndex
from .syntax import (
    FunctionNode,
    executed_nodes,
    is_dotted,
    keyword_value,
    parameter_defaults,
    parsed_annotation,
    subscript_items,
    union_members,
)


def check_injection(module: Module, handler: FunctionNode) -> Iterator[Problem]:
    for name, value in parameter_defaults(handler.args).items():
        if not isinstance(value, ast.Call) or module.resolve(value.func) not in {
            "fastapi.Depends",
            "fastapi.params.Depends",
        }:
            continue
        if value.args and _class_named(module, value.args[0], "Repository"):
            yield _direct_repository(module, value.args[0])
        elif value.args and _class_named(module, value.args[0], "Service"):
            yield module.problem(
                "injection/prefer-inject",
                value.lineno,
                f"Inject the service into {name}.",
            )
    for node in executed_nodes(handler.body):
        if not isinstance(node, ast.Call):
            continue
        if _class_named(module, node.func, "Repository"):
            yield _direct_repository(module, node.func)
        elif _class_named(module, node.func, "Service"):
            yield module.problem(
                "injection/manual-service-construction",
                node.lineno,
                f"Inject {ast.unparse(node.func)} instead of constructing it here.",
            )


def _direct_repository(module: Module, node: ast.expr) -> Problem:
    return module.problem(
        "injection/direct-repository-access",
        node.lineno,
        f"Move {ast.unparse(node)} access into an application service.",
    )


def _class_named(module: Module, node: ast.expr, suffix: str) -> bool:
    target = module.resolve(node)
    definition = module.source.definitions.get(target)
    return (
        target.endswith(suffix)
        and definition is not None
        and isinstance(definition.node, ast.ClassDef)
    )


def check_providers(module: Module) -> Iterator[Problem]:
    for item in module.declarations:
        if item.kind == "provider" and isinstance(item.node, ast.ClassDef):
            yield from _providers(module, item.node)


def _providers(module: Module, provider: ast.ClassDef) -> Iterator[Problem]:
    for method in provider.body:
        if not isinstance(method, ast.FunctionDef):
            continue
        registration = _registration(module, method)
        if registration is not None:
            yield module.problem(
                "injection/prefer-static-provider",
                method.lineno,
                f"Replace the method with {method.name} = {registration}.",
            )


def _registration(module: Module, method: ast.FunctionDef) -> str | None:
    match method:
        case ast.FunctionDef(
            decorator_list=[decorator],
            body=[ast.Return(value=ast.Call() as call)],
            returns=ast.expr() as returns,
        ) if is_dotted(call.func):
            marker, options = _provide_options(module, decorator)
            result = parsed_annotation(returns)
        case _:
            return None
    target = module.resolve(call.func)
    if marker is None or result is None or parameter_defaults(method.args):
        return None
    given = _parameters(module.source, module.name, method.args)
    required = _constructor_parameters(module.source, target)
    if given is None or required is None or not _forwards(call, given, required):
        return None
    arguments = [ast.unparse(call.func), *(ast.unparse(item) for item in options)]
    explicit = any(item.arg == "provides" for item in options)
    if not explicit and module.resolve(result) != target:
        arguments.append(f"provides={ast.unparse(result)}")
    return f"{ast.unparse(marker)}({', '.join(arguments)})"


def _provide_options(
    module: Module, decorator: ast.expr
) -> tuple[ast.expr | None, list[ast.keyword]]:
    match decorator:
        case ast.Call(func=marker, args=[], keywords=options):
            pass
        case _:
            marker, options = decorator, []
    if module.resolve(marker) not in {"dishka.provide", "dishka.provider.provide"}:
        return None, []
    return (None if any(item.arg is None for item in options) else marker), options


@dataclass(frozen=True, slots=True)
class _Parameters:
    positional: Mapping[str, str]
    keywords: Mapping[str, str]

    @property
    def types(self) -> dict[str, str]:
        return {**self.positional, **self.keywords}


def _forwards(call: ast.Call, given: _Parameters, required: _Parameters) -> bool:
    if len(call.args) > len(required.positional):
        return False
    bound: dict[str | None, ast.expr] = dict(
        zip(required.positional, call.args, strict=False)
    )
    bound.update((item.arg, item.value) for item in call.keywords)
    forwarded = {
        name: value.id for name, value in bound.items() if isinstance(value, ast.Name)
    }
    return (
        forwarded.keys() == required.types.keys()
        and sorted(forwarded.values()) == sorted(given.types)
        and all(
            given.types[forwarded[name]] == kind
            for name, kind in required.types.items()
        )
    )


def _constructor_parameters(source: SourceIndex, target: str) -> _Parameters | None:
    definition = source.definition(target)
    if (
        definition is None
        or not isinstance(definition.node, ast.ClassDef)
        or definition.node.decorator_list
    ):
        return None
    lineage = source.lineage(target)
    owners, opaque = lineage or ([target], True)
    if any(source.definition(f"{owner}.__new__") for owner in owners):
        return None
    constructor = source.definition(f"{target}.__init__")
    if constructor is None:
        signatures = [] if opaque else source.signatures(definition)
        if len(signatures) != 1:
            return None
        constructor = signatures[0]
    if (
        not isinstance(constructor.node, ast.FunctionDef)
        or constructor.node.decorator_list
    ):
        return None
    return _parameters(source, constructor.module, constructor.node.args)


def _parameters(
    source: SourceIndex, module: str, args: ast.arguments
) -> _Parameters | None:
    positional = [*args.posonlyargs, *args.args]
    if not positional or args.vararg or args.kwarg:
        return None
    groups: list[dict[str, str]] = []
    for group in (positional[1:], args.kwonlyargs):
        types: dict[str, str] = {}
        for param in group:
            annotation = param.annotation and parsed_annotation(param.annotation)
            if annotation is None:
                return None
            types[param.arg] = _type_key(source, annotation, module)
        groups.append(types)
    return _Parameters(*groups)


def _type_key(source: SourceIndex, node: ast.expr, module: str) -> str:
    match node:
        case ast.Subscript(value=value):
            items = [_type_key(source, item, module) for item in subscript_items(node)]
            return f"{_type_key(source, value, module)}[{', '.join(items)}]"
        case ast.BinOp(op=ast.BitOr()):
            return " | ".join(
                _type_key(source, item, module) for item in union_members(node)
            )
        case ast.Constant(value=None):
            return "None"
    return source.resolve(node, module) or f"{module}:{ast.dump(node)}"


def check_dependencies(module: Module, call: ast.Call) -> Iterator[Problem]:
    deps = keyword_value(call, "dependencies")
    if not isinstance(deps, ast.List | ast.Tuple):
        return
    for value in deps.elts:
        if not isinstance(value, ast.Call) or not value.args:
            continue
        if module.resolve(value.func) not in {
            "fastapi.Depends",
            "fastapi.params.Depends",
        }:
            continue
        gate = module.source.definitions.get(module.resolve(value.args[0]))
        if gate and any(
            isinstance(item, ast.Call)
            and module.source.resolve(item.func, gate.module) in GATES
            for item in gate.node.decorator_list
        ):
            yield module.problem(
                "routing/prefer-requires",
                value.lineno,
                f"Declare requires={ast.unparse(value.args[0])} for this gate.",
            )
