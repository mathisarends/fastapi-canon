import json
from collections import defaultdict
from collections.abc import Mapping, Sequence

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.features import FeaturePath, Features, directory
from fastapi_canon.codegen.identifiers import schema_name
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.templating import template_environment

from .fields import FieldTable
from .layout import WIDTH
from .modules import Module, import_lines
from .namespaces import client_class
from .schema import Declaration, SchemaTypes
from .transports import Transports

_VALIDATION = "ValidationProblem"


def feature_files(
    features: Features,
    types: SchemaTypes,
    names: SdkOperations,
    *,
    transports: Transports,
    fields: FieldTable,
) -> dict[str, str]:
    exports = {"createClient", "problemFrom"}
    if transports.flags.intersection({"http", "sse"}):
        exports.add("isHttpError")
    if duplicate := features.children[()] & exports:
        raise ClientNameError(
            f"Namespace {min(duplicate)!r} shadows an SDK export; set operation-names"
        )
    blocks = types.definitions(features)
    modules: dict[Module, dict[str, Declaration]] = defaultdict(dict)
    for name, block in blocks.items():
        kind = "events" if name in features.events else "models"
        modules[Module(features.owner(name), kind)][name] = block
    brands: dict[FeaturePath, dict[str, str]] = defaultdict(dict)
    for name, kind in sorted(types.brands.items()):
        path = features.owner(name)
        brands[path][name] = kind
        modules[Module(path, "models")][name] = Declaration("", frozenset())
    locations = {_VALIDATION: Module((), "problems")}
    for module, group in modules.items():
        locations.update(dict.fromkeys(group, module))
    _errors(modules, features, names, types=types, fields=fields)
    files = {}
    contracts = []
    for module, group in sorted(modules.items()):
        prefix = "src/" + directory(module.path)
        ids = brands.get(module.path, {}) if module.name == "models" else {}
        files[prefix + module.name + ".ts"] = _module(
            module, group, locations, brands=ids
        )
        if module.name != "errors":
            contracts.extend(
                import_lines(
                    sorted(group), module.relative(("transport",)), "export type"
                )
            )
    if contracts:
        files["src/transport/contracts.ts"] = "\n".join(contracts) + "\n"
    sockets = _socket_errors(features, types, names)
    for path in sorted(features.children):
        files["src/" + directory(path) + "index.ts"] = _index(
            path,
            modules,
            features,
            types=types,
            transports=transports,
            sockets=sockets.get(path, set()),
        )
    return files


def _errors(
    modules: dict[Module, dict[str, Declaration]],
    features: Features,
    names: SdkOperations,
    *,
    types: SchemaTypes,
    fields: FieldTable,
) -> None:
    for source in sorted(names.problem_names.values()):
        path = features.operations[source][:-1]
        operation = features.group(source)
        name = operation + "Problem"
        models = [types.models.names[raw] for raw in names.problems.get(source, ())]
        module = modules[Module(path, "errors")]
        if name in module:
            raise ClientNameError(f"Duplicate operation problem type: {name}")
        shapes = [*models]
        if source in fields.inputs:
            inputs = _input_fields(module, operation + "Field", fields.paths(source))
            shapes.append(f"{_VALIDATION}<{{ {inputs} }}>")
        checks = ", ".join([json.dumps(source), *("is" + model for model in models)])
        module[name] = Declaration(
            f"export type {name} ={_union(shapes)};\n"
            f"export const with{operation}Errors = forOperation<{name}>({checks});",
            frozenset(
                models if source not in fields.inputs else [*models, _VALIDATION]
            ),
        )


def _input_fields(
    module: dict[str, Declaration], alias: str, paths: Mapping[str, tuple[str, ...]]
) -> str:
    fields = []
    for source, names in paths.items():
        shape = " | ".join(names) or "never"
        if names and source in {"body", "params"}:
            if alias in module:
                raise ClientNameError(f"Duplicate operation field type: {alias}")
            module[alias] = Declaration(
                f"export type {alias} ={_union(names)};", frozenset()
            )
            shape = alias
        fields.append(f"{source}: {shape}")
    return "; ".join(fields)


def _union(members: Sequence[str]) -> str:
    flat = " | ".join(members)
    if len(flat) <= WIDTH:
        return " " + flat
    return "".join(f"\n  | {member}" for member in members)


def _module(
    module: Module,
    group: Mapping[str, Declaration],
    locations: Mapping[str, Module],
    *,
    brands: dict[str, str],
) -> str:
    imports: dict[str, set[str]] = defaultdict(set)
    blocks = []
    for _, declaration in sorted(group.items()):
        for name in declaration.dependencies - group.keys():
            imports[locations[name].relative(module.path)].add(name)
        if declaration.source:
            blocks.append(declaration.source)
    if brands:
        env = template_environment("fastapi_canon.codegen", trim_blocks=True)
        template = env.get_template("app-brands.ts.j2")
        blocks.append(template.render(brands=brands).strip())
    lines = []
    if module.name == "errors":
        guards = {"forOperation"}
        for block in group.values():
            guards.update("is" + name for name in block.dependencies - {_VALIDATION})
        lines += import_lines(
            sorted(guards), Module((), "problems").relative(module.path)
        )
    for source, symbols in sorted(imports.items()):
        lines.extend(import_lines(sorted(symbols), source, "import type"))
    if lines:
        blocks.insert(0, "\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _socket_errors(
    features: Features, types: SchemaTypes, names: SdkOperations
) -> dict[FeaturePath, set[str]]:
    exports: dict[FeaturePath, set[str]] = defaultdict(set)
    models = types.models
    for source, problems in names.problems.items():
        if source.startswith("websocket:"):
            for raw in problems:
                code = models.schemas[raw]["properties"]["code"]["const"]
                name = schema_name(code) + "Error"
                path = features.owner(models.names[raw])
                exports[path].add(f"{name} as WebSocket{name}")
    return exports


def _index(
    path: FeaturePath,
    modules: Mapping[Module, dict[str, Declaration]],
    features: Features,
    *,
    types: SchemaTypes,
    transports: Transports,
    sockets: set[str],
) -> str:
    lines = []
    seen = features.children[path].copy()
    if path:
        client = client_class(path)
        seen.add(client)
        lines.append(f'export type {{ {client} }} from "./client.ts";')
    for kind in ("models", "events", "errors"):
        names = set(modules.get(Module(path, kind), {}))
        if duplicate := seen & names:
            raise ClientNameError(
                f"Duplicate TypeScript SDK export: {min(duplicate)}."
                " Set model-names or operation-names"
            )
        seen.update(names)
        for group, statement in (
            (names & types.brands.keys(), "export"),
            (names - types.brands.keys() - set(transports.stream_enums), "export type"),
        ):
            if group:
                lines += import_lines(sorted(group), f"./{kind}.ts", statement)
    prefix = "../" * len(path) or "./"
    if sockets:
        lines += import_lines(
            sorted(sockets), f"{prefix}transport/websocket/index.ts", "export"
        )
    for symbols, filename, mode in (
        (transports.stream_types, "index", "export type"),
        (transports.stream_enums, "types", "export"),
    ):
        owned = sorted(name for name in symbols if features.owner(name) == path)
        if owned:
            lines += import_lines(owned, f"{prefix}transport/sse/{filename}.ts", mode)
    for child in sorted(features.children[path]):
        lines.append(f'export * as {child} from "./{child}/index.ts";')
    return "".join(line + "\n" for line in lines)
