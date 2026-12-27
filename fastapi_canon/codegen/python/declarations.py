import ast
from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple

from fastapi_canon.codegen.features import FeaturePath, Features, directory
from fastapi_canon.codegen.identifiers import schema_name
from fastapi_canon.codegen.templating import python_import

from .http import PythonMethod


class Module(NamedTuple):
    path: FeaturePath
    name: str

    def relative(self, origin: FeaturePath) -> str:
        root = 0
        while (
            root < min(len(origin), len(self.path)) and origin[root] == self.path[root]
        ):
            root += 1
        return "." * (1 + len(origin) - root) + ".".join((*self.path[root:], self.name))


class _Import(NamedTuple):
    source: str
    symbol: str


class _Definition(NamedTuple):
    text: str
    references: frozenset[str]
    rebuild: bool


class Declarations:
    def __init__(self, features: Features) -> None:
        self.features = features
        self._imports: dict[str, _Import] = {}
        self._blocks: dict[str, _Definition] = {}
        self.locations: dict[str, Module] = {}

    def add(self, source: str) -> None:
        lines = source.splitlines()
        for item in ast.parse(source).body:
            if isinstance(item, ast.ImportFrom | ast.Import):
                self._import(item)
                continue
            match item:
                case ast.ClassDef(name=name) | ast.TypeAlias(name=ast.Name(id=name)):
                    pass
                case ast.Assign(targets=[ast.Name(id=name)]):
                    pass
                case _:
                    continue
            text = "\n".join(lines[item.lineno - 1 : item.end_lineno])
            names = frozenset(
                node.id
                for node in ast.walk(item)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
            )
            rebuild = isinstance(item, ast.ClassDef) and bool(
                names & {"BaseModel", "_WireModel"}
            )
            self._blocks[name] = _Definition(text, names, rebuild)

    def plan(self, methods: list[PythonMethod]) -> None:
        features = self.features
        for method in methods:
            path = features.operations[method.source][:-1]
            for name in method.models:
                features.use(name, path)
            if method.source.startswith("sse:"):
                prefix = schema_name(method.source[4:])
                for name in self._blocks.keys() - features.owners.keys():
                    if name.startswith(prefix):
                        features.use(name, path)
        self._assign_dependencies()
        events = self._event_types()
        for name in self._blocks:
            if name != "_WireModel":
                kind = "events" if name in events else "models"
                self.locations[name] = Module(features.owner(name), kind)

    def _assign_dependencies(self) -> None:
        features = self.features
        pending = list(self._blocks)
        while pending:
            name = pending.pop()
            for reference in self._blocks[name].references & self._blocks.keys():
                previous = features.owners.get(reference)
                features.use(reference, features.owner(name))
                if previous != features.owner(reference):
                    pending.append(reference)

    def _event_types(self) -> set[str]:
        events = self.features.events & self._blocks.keys()
        pending = list(self._blocks.keys() - events)
        while pending:
            name = pending.pop()
            for reference in self._blocks[name].references & events:
                events.remove(reference)
                pending.append(reference)
        return events

    def imports(self, path: FeaturePath, names: Iterable[str]) -> list[str]:
        groups: dict[str, list[str]] = defaultdict(list)
        for name in names:
            groups[self.locations[name].relative(path)].append(name)
        return [
            python_import(module, sorted(group))
            for module, group in sorted(groups.items())
        ]

    def render(self) -> dict[str, str]:
        modules: dict[Module, list[str]] = defaultdict(list)
        for name, module in self.locations.items():
            modules[module].append(name)
        return {
            directory(module.path) + module.name + ".py": self._render(module, names)
            for module, names in modules.items()
        }

    def _render(self, module: Module, names: list[str]) -> str:
        if any("_WireModel" in self._blocks[name].references for name in names):
            names = ["_WireModel", *names]
        needed: set[str] = set()
        for name in names:
            needed.update(self._blocks[name].references)
        needed.difference_update(names)
        imports = ["from __future__ import annotations"]
        groups: dict[str, set[str]] = defaultdict(set)
        for name in needed & self._imports.keys():
            source, symbol = self._imports[name]
            if source == ".":
                source = "." * (len(module.path) + 1) + "transport"
            groups[source].add(symbol)
        for source, symbols in sorted(groups.items()):
            if source:
                imports.append(python_import(source, sorted(symbols)))
            else:
                imports.extend("import " + symbol for symbol in sorted(symbols))
        imports.extend(self.imports(module.path, needed & self.locations.keys()))
        blocks = ["\n".join(imports), *(self._blocks[name].text for name in names)]
        rebuild = [
            f"{name}.model_rebuild()" for name in names if self._blocks[name].rebuild
        ]
        if rebuild:
            blocks.append("\n".join(rebuild))
        return "\n\n\n".join(blocks) + "\n"

    def _import(self, node: ast.ImportFrom | ast.Import) -> None:
        source = ""
        if isinstance(node, ast.ImportFrom):
            source = "." * node.level + (node.module or "")
            if source == "..models":
                return
        for item in node.names:
            alias = (
                f" as {item.asname}" if item.asname and item.asname != item.name else ""
            )
            self._imports[item.asname or item.name] = _Import(source, item.name + alias)
