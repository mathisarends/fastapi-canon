import ast
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib.util import resolve_name
from itertools import chain
from pathlib import Path

from fastapi_canon.errors import ConfigurationError

from .syntax import imported_statements

_KINDS = frozenset({"Feature", "Router"})


@dataclass(frozen=True, slots=True)
class Component:
    kind: str
    module: str
    name: str
    path: Path
    line: int
    uses: frozenset[str]

    @property
    def qualified_name(self) -> str:
        return f"{self.module}.{self.name}"


@dataclass(frozen=True, slots=True)
class _Module:
    name: str
    path: Path
    tree: ast.Module
    imports: Mapping[str, str]


def read_components(package: str, locations: Sequence[Path]) -> tuple[Component, ...]:
    found = chain.from_iterable(_modules(package, item) for item in locations)
    modules = {module.name: module for module in found}
    components = (_components(module, modules) for module in tuple(modules.values()))
    return tuple(chain.from_iterable(components))


def _modules(package: str, location: Path) -> Iterator[_Module]:
    if location.is_file():
        yield _read(package, location)
        return
    for path in sorted(location.rglob("*.py")):
        parts = path.relative_to(location).with_suffix("").parts
        if all(part.isidentifier() for part in parts):
            names = parts[:-1] if path.name == "__init__.py" else parts
            yield _read(".".join((package, *names)), path)


def _components(module: _Module, modules: dict[str, _Module]) -> Iterator[Component]:
    for statement in module.tree.body:
        match statement:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=ast.Call() as call)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.Call() as call)
            ):
                source, _, kind = _target(call.func, module, modules).rpartition(".")
            case _:
                continue
        if kind in _KINDS and source.partition(".")[0] == "fastapi_canon":
            uses = frozenset(_used(call, module, modules))
            yield Component(
                kind, module.name, name, module.path, statement.lineno, uses
            )


def _used(
    call: ast.Call, module: _Module, modules: dict[str, _Module]
) -> Iterator[str]:
    for argument in (*call.args, *(keyword.value for keyword in call.keywords)):
        for node in ast.walk(argument):
            if isinstance(node, ast.Name | ast.Attribute):
                yield _target(node, module, modules)


def _target(node: ast.expr, module: _Module, modules: dict[str, _Module]) -> str:
    name = _dotted(node, module)
    seen: set[str] = set()
    while name not in seen:
        seen.add(name)
        owner, _, member = name.rpartition(".")
        if owner not in modules:
            imported = _local_module(owner, module)
            if imported is None:
                break
            modules[owner] = imported
        name = modules[owner].imports.get(member, name)
    return name


def _local_module(name: str, origin: _Module) -> _Module | None:
    package, _, relative = name.partition(".")
    if not package or package != origin.name.partition(".")[0]:
        return None
    depth = origin.name.count(".") + int(origin.path.name == "__init__.py")
    base = origin.path.parents[depth] / package
    path = base.joinpath(*relative.split(".")) if relative else base
    for source in (path / "__init__.py", path.with_suffix(".py")):
        if source.is_file():
            return _read(name, source)
    return None


def _read(name: str, path: Path) -> _Module:
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except SyntaxError as error:
        raise ConfigurationError(f"{path}:{error.lineno}: {error.msg}") from None
    parent = name if path.name == "__init__.py" else name.rpartition(".")[0]
    imports: dict[str, str] = {}
    for statement in imported_statements(tree.body):
        imports.update(_imported_names(statement, parent))
    return _Module(name, path, tree, imports)


def _imported_names(statement: ast.stmt, package: str) -> dict[str, str]:
    match statement:
        case ast.Import(names=names):
            roots = [alias.name.partition(".")[0] for alias in names]
            return {
                alias.asname or root: alias.name if alias.asname else root
                for alias, root in zip(names, roots, strict=True)
            }
        case ast.ImportFrom(module=module, names=names, level=level):
            source = resolve_name("." * level + (module or ""), package)
            return {
                alias.asname or alias.name: f"{source}.{alias.name}" for alias in names
            }
        case _:
            return {}


def _dotted(node: ast.expr, module: _Module) -> str:
    match node:
        case ast.Name(id=name):
            return module.imports.get(name, f"{module.name}.{name}")
        case ast.Attribute(value=value, attr=attribute):
            return f"{_dotted(value, module)}.{attribute}"
        case _:
            return ""
