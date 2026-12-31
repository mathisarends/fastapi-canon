import ast
from collections.abc import Iterator, Sequence

from .inventory import GATES, Declaration, Module, Problem
from .source import SourceIndex
from .syntax import (
    FunctionNode,
    executed_nodes,
    keyword_value,
    parameter_defaults,
    parsed_annotation,
)


def check_injection(module: Module, handler: FunctionNode) -> Iterator[Problem]:
    for name, value in parameter_defaults(handler.args).items():
        if not isinstance(value, ast.Call) or module.resolve(value.func) not in {
            "fastapi.Depends",
            "fastapi.params.Depends",
        }:
            continue
        if value.args and _service(module, value.args[0]):
            yield module.problem(
                "injection/prefer-inject",
                value.lineno,
                f"Inject the service into {name}.",
            )
    for node in executed_nodes(handler.body):
        if isinstance(node, ast.Call) and _service(module, node.func):
            yield module.problem(
                "injection/manual-service-construction",
                node.lineno,
                f"Inject {ast.unparse(node.func)} instead of constructing it here.",
            )


def _service(module: Module, node: ast.expr) -> bool:
    target = module.resolve(node)
    definition = module.source.definitions.get(target)
    return (
        target.endswith("Service")
        and definition is not None
        and isinstance(definition.node, ast.ClassDef)
    )


def check_providers(
    module: Module, declarations: Sequence[Declaration]
) -> Iterator[Problem]:
    for item in declarations:
        if item.kind == "provider" and isinstance(item.node, ast.ClassDef):
            yield from _providers(module, item.node)


def _providers(module: Module, provider: ast.ClassDef) -> Iterator[Problem]:
    for method in provider.body:
        if not isinstance(method, ast.FunctionDef) or len(method.decorator_list) != 1:
            continue
        decorator = method.decorator_list[0]
        if isinstance(decorator, ast.Call):
            decorator = decorator.func
        if module.resolve(decorator) not in {
            "dishka.provide",
            "dishka.provider.provide",
        }:
            continue
        if _forwarder(module, method):
            yield module.problem(
                "injection/prefer-static-provider",
                method.lineno,
                f"Consider registering {method.name} with provide() directly.",
            )


def _forwarder(module: Module, method: ast.FunctionDef) -> bool:
    match method.body:
        case [
            ast.Return(
                value=ast.Call(func=ast.Name() as target, args=args, keywords=[])
            )
        ]:
            params = [*method.args.posonlyargs, *method.args.args][1:]
            if method.args.defaults or len(params) != len(args):
                return False
            if not all(
                isinstance(arg, ast.Name) and arg.id == param.arg
                for arg, param in zip(args, params, strict=True)
            ):
                return False
            dependencies = _dependencies(module.source, module.name, method.args)
            if dependencies is None:
                return False
            return dependencies == _constructor_dependencies(
                module.source, module.resolve(target)
            )
    return False


def _constructor_dependencies(source: SourceIndex, target: str) -> list[str] | None:
    definition = source.definition(target)
    if definition is None or not isinstance(definition.node, ast.ClassDef):
        return None
    constructor = source.definition(f"{target}.__init__")
    if constructor is None:
        lineage = source.lineage(target)
        if lineage is None or lineage[1]:
            return None
        signatures = source.signatures(definition)
        if len(signatures) != 1:
            return None
        constructor = signatures[0]
    if (
        not isinstance(constructor.node, ast.FunctionDef)
        or constructor.node.decorator_list
    ):
        return None
    return _dependencies(source, constructor.module, constructor.node.args)


def _dependencies(
    source: SourceIndex, module: str, args: ast.arguments
) -> list[str] | None:
    positional = [*args.posonlyargs, *args.args]
    if not positional or args.vararg or args.kwarg or args.kwonlyargs:
        return None
    dependencies = []
    for param in positional[1:]:
        if param.annotation is None:
            return None
        annotation = parsed_annotation(param.annotation)
        if annotation is None:
            return None
        dependencies.append(
            source.resolve(annotation, module) or f"{module}:{ast.dump(annotation)}"
        )
    return dependencies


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
