import ast
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from .policy import Policy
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
_FACTORIES = {
    "router": ROUTERS | NATIVE,
    "feature": FEATURES,
    "background": {
        "fastapi_canon.Background",
        "fastapi_canon.composition.background.handlers.Background",
    },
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


@dataclass(frozen=True, slots=True)
class Module:
    name: str
    source: SourceIndex
    policy: Policy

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

    def problem(self, code: str, line: int, message: str) -> Problem:
        return Problem(code, self.path, line, message)

    def resolve(self, node: ast.expr) -> str:
        if not is_dotted(node):
            return ""
        return self.source.resolve(node, self.name) or ""

    def declarations(self) -> Iterator[Declaration]:
        for node in self.body:
            match node:
                case (
                    ast.Assign(targets=[ast.Name(id=name)], value=ast.Call() as call)
                    | ast.AnnAssign(target=ast.Name(id=name), value=ast.Call() as call)
                ):
                    target = self.resolve(call.func)
                    for kind, constructors in _FACTORIES.items():
                        if target in constructors:
                            yield Declaration(kind, name, call)
                case ast.ClassDef():
                    role = self._class_role(node)
                    if role:
                        yield Declaration(role, node.name, node)
                case ast.FunctionDef() | ast.AsyncFunctionDef():
                    for decorator in node.decorator_list:
                        if (
                            isinstance(decorator, ast.Call)
                            and self.resolve(decorator.func) in GATES
                        ):
                            yield Declaration("gate", node.name, node)
                            break

    def _class_role(self, node: ast.ClassDef) -> str:
        bases = self.source.mro(f"{self.name}.{node.name}") or ()
        parents = {self.resolve(base) for base in node.bases}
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


def feature_of(name: str, policy: Policy) -> str:
    if policy.features:
        for root in policy.features:
            if name.startswith(root + "."):
                part = name.removeprefix(root + ".").partition(".")[0]
                return f"{root}.{part}"
        return ""
    parts = name.split(".")
    if "features" not in parts[:-1]:
        return ""
    return ".".join(parts[: parts.index("features") + 2])


def layer_of(parts: tuple[str, ...], policy: Policy) -> str:
    if parts:
        for layer, folder in policy.layers.items():
            if parts[0] == folder:
                return layer
    return ""
