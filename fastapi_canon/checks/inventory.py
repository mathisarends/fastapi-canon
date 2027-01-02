from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from importlib.util import resolve_name
from pathlib import Path
from typing import NamedTuple, cast

from .policy import Policy
from .scan import ParsedModule
from .source import ERROR_CATEGORIES, ERROR_CONSTRUCTORS, SourceIndex
from .syntax import FunctionNode, is_dotted

ROUTERS = {"fastapi_canon.Router", "fastapi_canon.routing.api_router.Router"}
NATIVE = {"fastapi.APIRouter", "fastapi.routing.APIRouter"}
FEATURES = {"fastapi_canon.Feature", "fastapi_canon.composition.feature.Feature"}
ERRORS = ERROR_CONSTRUCTORS | {"fastapi_canon.error.Error"}
PYDANTIC_MODELS = {
    "pydantic.BaseModel",
    "pydantic.main.BaseModel",
    "pydantic.v1.BaseModel",
}
APPLICATIONS = {
    "fastapi_canon.Application",
    "fastapi_canon.Worker",
    "fastapi_canon.composition.application.Application",
    "fastapi_canon.composition.Worker",
    "fastapi_canon.composition.worker.Worker",
}
BACKGROUNDS = {
    "fastapi_canon.Background",
    "fastapi_canon.composition.background.handlers.Background",
}
_FACTORIES = {
    "router": ROUTERS | NATIVE,
    "feature": FEATURES,
    "background": BACKGROUNDS,
    "mapping": ERRORS | ERROR_CATEGORIES,
    "model": {"sqlalchemy.Table", "sqlalchemy.schema.Table"},
}
GATES = {
    "fastapi_canon.gate",
    "fastapi_canon.authenticated",
    "fastapi_canon.permission",
}
_BASES = {
    "provider": {
        "dishka.Provider",
        "dishka.provider.Provider",
        "dishka.provider.provider.Provider",
    },
    "model": {"sqlmodel.SQLModel", "sqlalchemy.orm.DeclarativeBase"},
    "schema": PYDANTIC_MODELS,
    "exception": {"builtins.Exception"},
}


@dataclass(frozen=True, slots=True)
class Problem:
    code: str
    path: Path
    line: int
    message: str


@dataclass(frozen=True, slots=True)
class Declaration:
    kind: str
    name: str
    node: ast.Call | ast.ClassDef | FunctionNode


class _Result(NamedTuple):
    inputs: Mapping[str, ParsedModule]
    items: tuple[object, ...]


class ModuleResults:
    def __init__(self) -> None:
        self._results: dict[tuple[object, str], _Result] = {}

    def get[T](
        self, module: Module, compute: Callable[[Module], Iterable[T]]
    ) -> tuple[T, ...]:
        source = module.source
        key = compute, module.name
        result = self._results.get(key)
        if result is None or any(
            source.syntax(name) is not parsed for name, parsed in result.inputs.items()
        ):
            with source.track_usage():
                items = tuple(compute(module))
                names = {module.name, *source.touched}
            inputs = {name: source.syntax(name) for name in names}
            result = self._results[key] = _Result(inputs, items)
        return cast("tuple[T, ...]", result.items)


@dataclass(frozen=True, slots=True)
class Module:
    name: str
    source: SourceIndex
    policy: Policy
    results: ModuleResults

    @property
    def path(self) -> Path:
        return self.source.paths[self.name]

    @property
    def body(self) -> Sequence[ast.stmt]:
        return self.source.statements(self.name)

    @property
    def feature(self) -> str:
        return feature_of(self.name, self.policy)

    @property
    def local(self) -> tuple[str, ...]:
        if not self.feature or self.name == self.feature:
            return ()
        return tuple(self.name.removeprefix(self.feature + ".").split("."))

    @property
    def layer(self) -> str:
        return layer_of(self.local, self.policy)

    @property
    def declarations(self) -> tuple[Declaration, ...]:
        return self.reuse(_declarations)

    def reuse[T](self, compute: Callable[[Module], Iterable[T]]) -> tuple[T, ...]:
        return self.results.get(self, compute)

    def at(self, scope: str) -> Module:
        return replace(self, name=scope)

    def imported_package(self, node: ast.ImportFrom) -> str:
        package = (
            self.name
            if self.path.name == "__init__.py"
            else self.name.rpartition(".")[0]
        )
        return resolve_name("." * node.level + (node.module or ""), package)

    def exports(self, package: str) -> frozenset[str]:
        paths = self.source.paths
        path = paths.get(package)
        if path is None or path.name != "__init__.py":
            return frozenset()
        return self.source.syntax(package).exports

    def problem(self, code: str, line: int, message: str) -> Problem:
        return Problem(code, self.path, line, message)

    def resolve(self, node: ast.expr) -> str:
        if not is_dotted(node):
            return ""
        return self.source.resolve(node, self.name) or ""


def loaded_names(module: Module) -> Iterator[str]:
    for node in module.source.syntax(module.name).facts.loads:
        yield module.resolve(node)


def feature_of(name: str, policy: Policy) -> str:
    for root in (*policy.platform, *policy.features):
        if name.startswith(root + "."):
            part = name.removeprefix(root + ".").partition(".")[0]
            return f"{root}.{part}"
    if policy.features:
        return ""
    parts = name.split(".")
    if "features" not in parts[:-1]:
        return ""
    return ".".join(parts[: parts.index("features") + 2])


def in_platform(name: str, policy: Policy) -> bool:
    return any(name.startswith(root + ".") for root in policy.platform)


def layer_of(parts: tuple[str, ...], policy: Policy) -> str:
    if parts:
        for layer, folder in policy.layers.items():
            if parts[0] == folder:
                return layer
    return ""


def _declarations(module: Module) -> Iterator[Declaration]:
    for node in module.body:
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=ast.Call() as call)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.Call() as call)
            ):
                target = module.resolve(call.func)
                for kind, constructors in _FACTORIES.items():
                    if target in constructors:
                        yield Declaration(kind, name, call)
            case ast.ClassDef():
                role = _class_role(module, node)
                if role:
                    yield Declaration(role, node.name, node)
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                for decorator in node.decorator_list:
                    if (
                        isinstance(decorator, ast.Call)
                        and module.resolve(decorator.func) in GATES
                    ):
                        yield Declaration("gate", node.name, node)
                        break


def _class_role(module: Module, node: ast.ClassDef) -> str:
    bases = module.source.mro(f"{module.name}.{node.name}") or ()
    parents = {module.resolve(base) for base in node.bases}
    if parents.intersection(
        {"abc.ABC", "typing.Protocol", "typing_extensions.Protocol"}
    ):
        return ""
    parents.update(bases)
    for kind, names in _BASES.items():
        if parents.intersection(names):
            return kind
    if node.name.endswith("Service"):
        return "service"
    if node.name.endswith("Repository"):
        return "repository"
    return ""
