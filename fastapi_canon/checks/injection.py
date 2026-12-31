import ast
from collections.abc import Iterator, Sequence

from .inventory import GATES, Declaration, Module, Problem
from .syntax import FunctionNode, executed_nodes, keyword_value, parameter_defaults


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
        if _forwarder(method):
            yield module.problem(
                "injection/prefer-static-provider",
                method.lineno,
                f"Consider registering {method.name} with provide() directly.",
            )


def _forwarder(method: ast.FunctionDef) -> bool:
    match method.body:
        case [
            ast.Return(value=ast.Call(func=ast.Name(id=name), args=args, keywords=[]))
        ]:
            params = method.args
            if params.vararg or params.kwarg or params.kwonlyargs or params.defaults:
                return False
            parameters = [param.arg for param in params.args[1:] if param.annotation]
            return (
                name[:1].isupper()
                and len(parameters) == len(args) == len(params.args) - 1
                and all(
                    isinstance(arg, ast.Name) and arg.id == param
                    for arg, param in zip(args, parameters, strict=True)
                )
            )
    return False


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
