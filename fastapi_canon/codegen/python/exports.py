from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from fastapi_canon.codegen.errors import ClientNameError, UnsupportedContractError
from fastapi_canon.codegen.features import FeaturePath, directory
from fastapi_canon.codegen.identifiers import schema_name
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import problem_uri
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.templating import python_import

from .declarations import Declarations, Module
from .http import ProblemType
from .transports import PythonTransports, protocol_exports, transport_exports


class ExceptionType(NamedTuple):
    name: str
    model: str
    embedded: str | None
    code: str


class Exports:
    def __init__(self, models: Declarations, names: SdkOperations) -> None:
        self.models = models
        self.names = names
        self._groups: dict[FeaturePath, dict[str, list[str]]] = defaultdict(dict)
        self._errors: dict[FeaturePath, list[ExceptionType]] = defaultdict(list)

    def errors(self, problems: list[ProblemType], catalog: SdkModels) -> dict[str, str]:
        features = self.models.features
        http = {problem.uri: problem.name for problem in problems}
        for problem in problems:
            path = features.owner(problem.model)
            self._errors[path].append(
                ExceptionType(
                    problem.name, problem.model, problem.embedded, problem.uri
                )
            )
        sockets = set()
        names = self.names
        for source in sorted(names.problem_names.values()):
            path = features.operations[source][:-1]
            errors = set()
            for raw in self.names.problems[source]:
                if source.startswith("webrtc:"):
                    errors.add(raw)
                    continue
                schema = catalog.schemas[raw]
                if source.startswith("websocket:"):
                    code = schema["properties"]["code"]["const"]
                    name = "WebSocket" + schema_name(code) + "Error"
                    if name not in sockets:
                        sockets.add(name)
                        model = catalog.names[raw]
                        self._errors[features.owner(model)].append(
                            ExceptionType(name, model, None, code)
                        )
                    errors.add(name)
                elif (uri := problem_uri(schema)) and uri in http:
                    errors.add(http[uri])
                else:
                    raise UnsupportedContractError(
                        f"No exception for {raw} on {source}"
                    )
            self._groups[path][features.group(source) + "Errors"] = sorted(errors)
        return self._error_files(sockets)

    def _error_files(self, sockets: set[str]) -> dict[str, str]:
        files = {}
        modules = {}
        for path, declarations in self._errors.items():
            for declaration in declarations:
                modules[declaration.name] = Module(path, "errors")
        for path in self._errors.keys() | self._groups.keys():
            files[directory(path) + "errors.py"] = self._exceptions(
                path, modules, sockets
            )
        if modules.keys() - sockets:
            bindings = []
            imports = ["from .problem import ProblemTypes"]
            for name in sorted(modules.keys() - sockets):
                imports.append(
                    python_import(modules[name].relative(("transport",)), [name])
                )
                bindings.append(
                    f"        {name}.problem_type: ({name}, {name}.problem_adapter),"
                )
            files["transport/registry.py"] = "\n".join(
                [
                    *imports,
                    "",
                    "PROBLEMS = ProblemTypes(",
                    "    {",
                    *bindings,
                    "    }",
                    ")",
                    "",
                ]
            )
        return files

    def _exceptions(
        self, path: FeaturePath, modules: Mapping[str, Module], sockets: set[str]
    ) -> str:
        root = "." * (len(path) + 1)
        imports = []
        blocks = []
        models = set()
        if self._errors[path]:
            imports += [
                "from pydantic import TypeAdapter",
                "",
                f"from {root}transport import ProblemError",
            ]
        for error in sorted(self._errors[path]):
            models.add(error.model)
            payload = error.model
            if error.embedded and error.embedded != error.model:
                models.add(error.embedded)
                payload += " | " + error.embedded
            field = "code" if error.name in sockets else "problem_type"
            blocks.append(
                f"class {error.name}(ProblemError[{payload}]):\n"
                f"    {field} = {error.code!r}\n"
                f"    problem_adapter = TypeAdapter({error.model})"
            )
        imports.extend(self.models.imports(path, models))
        others: dict[str, set[str]] = defaultdict(set)
        groups = []
        for name, members in sorted(self._groups[path].items()):
            for member in members:
                module = modules.get(member, Module(("transport",), "webrtc"))
                if path != module.path:
                    others[module.relative(path)].add(member)
            values = ", ".join(members) + ("," if len(members) == 1 else "")
            groups.append(f"{name} = ({values})")
        for source, symbols in sorted(others.items()):
            imports.append(python_import(source, sorted(symbols)))
        if imports:
            blocks.insert(0, "\n".join(imports))
        if groups:
            blocks.append("\n".join(groups))
        return "\n\n\n".join(blocks) + "\n"

    def contracts(self) -> str:
        sources: dict[str, list[str]] = defaultdict(list)
        for path, declarations in self._errors.items():
            for error in declarations:
                if error.name.startswith("WebSocket"):
                    sources[Module(path, "errors").relative(("transport",))[1:]].append(
                        error.name
                    )
        locations = self.models.locations
        for name, location in locations.items():
            sources[location.relative(("transport",))[1:]].append(name)
        return facade(sources) if sources else ""

    def packages(
        self,
        client: str,
        transports: PythonTransports,
        *,
        forms: Mapping[FeaturePath, list[str]],
        webrtc_errors: list[str],
    ) -> dict[str, str]:
        features = self.models.features
        files = {}
        shared = transport_exports(transports.flags)
        protocols = protocol_exports(transports.flags, webrtc_errors)
        files["transport/__init__.py"] = facade(shared)
        locations = self.models.locations
        for path, children in sorted(features.children.items()):
            groups: dict[str, list[str]] = defaultdict(list)
            if path:
                groups["client"].append(schema_name(path[-1]) + "Client")
            else:
                groups["client"].append(client)
                for exports in shared.values():
                    groups["transport"].extend(exports)
                for protocol, exports in protocols.items():
                    groups[f"transport.{protocol}"].extend(exports)
            for name, module in locations.items():
                if module.path == path:
                    groups[module.name].append(name)
            groups["forms"].extend(forms.get(path, []))
            groups["errors"].extend(e.name for e in self._errors[path])
            groups["errors"].extend(self._groups[path])
            groups[""].extend(sorted(children))
            files[directory(path) + "__init__.py"] = facade(groups)
        return files


def facade(groups: Mapping[str, Iterable[str]]) -> str:
    lines = []
    seen: set[str] = set()
    for module, names in sorted(groups.items()):
        items = sorted(names, key=str.casefold)
        for name in items:
            if name in seen:
                raise ClientNameError(
                    f"Duplicate Python SDK export: {name}."
                    " Set model-names or operation-names"
                )
            seen.add(name)
        if items:
            lines.append(python_import("." + module, items))
    exports = "".join(
        f'    "{name}",\n' for name in sorted(seen, key=lambda n: (not n.isupper(), n))
    )
    return "\n".join(lines) + f"\n\n__all__ = [\n{exports}]\n"
