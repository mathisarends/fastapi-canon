import ast
from collections.abc import Iterator
from dataclasses import dataclass

from .annotations import Annotation, annotation
from .inventory import Module, Problem
from .syntax import FunctionNode

_INJECT = {
    "fastapi_canon.Inject",
    "fastapi_canon.routing.injection.Inject",
    "dishka.FromDishka",
    "dishka.integrations.fastapi.FromDishka",
}
_SCOPED = {
    "fastapi_canon.Scoped",
    "fastapi_canon.composition.Scoped",
    "fastapi_canon.composition.scopes.Scoped",
}


@dataclass(frozen=True, slots=True)
class HandlerDependency:
    parameter: ast.arg
    target: str
    scoped: bool
    repository: bool


def dependencies(module: Module, handler: FunctionNode) -> Iterator[HandlerDependency]:
    for param in ast.iter_child_nodes(handler.args):
        if not isinstance(param, ast.arg) or param.annotation is None:
            continue
        wrapper = annotation(module, param.annotation)
        if wrapper.name not in _INJECT or len(wrapper.arguments) != 1:
            continue
        declared = _inner(module, wrapper)
        scoped = declared.name in _SCOPED
        if scoped and len(declared.arguments) == 1:
            declared = _inner(module, declared)
        definition = module.source.definitions.get(declared.name)
        if not definition or not isinstance(definition.node, ast.ClassDef):
            continue
        layer = module.at(definition.module).layer
        repository = definition.node.name.endswith("Repository")
        if repository or (layer == "application" and _service(module, declared.name)):
            yield HandlerDependency(param, declared.name, scoped, repository)


def _inner(module: Module, outer: Annotation) -> Annotation:
    return annotation(module, outer.arguments[0], scope=outer.scope)


def _service(module: Module, target: str) -> bool:
    return target.endswith("Service") or any(
        module.source.method(target, name) is not None
        for name in ("__call__", "execute", "run", "handle")
    )


def check_handler_dependencies(
    module: Module, handler: FunctionNode, items: tuple[HandlerDependency, ...]
) -> Iterator[Problem]:
    services: dict[str, str] = {}
    for item in items:
        if item.repository:
            yield module.problem(
                "injection/direct-repository-access",
                item.parameter.lineno,
                f"{handler.name} injects {item.target.rpartition('.')[2]} directly. "
                "Move repository access into an application service.",
            )
        else:
            services[item.target] = item.parameter.arg
    if len(services) > 1:
        yield module.problem(
            "injection/excess-application-services",
            handler.lineno,
            f"{handler.name} injects {len(services)} application services "
            f"({', '.join(services.values())}). Consider a single use case.",
        )
