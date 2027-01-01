import json
from collections import defaultdict
from collections.abc import Iterator, Set
from typing import Any

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.features import FeaturePath, Features, directory
from fastapi_canon.codegen.identifiers import schema_name, typescript_fields
from fastapi_canon.codegen.schema_emitter import typescript_doc

from .layout import BODY_INDENT, WIDTH, Argument, Code, call
from .modules import Module, client_type, import_lines
from .namespace import Namespace, SessionNamespace
from .operations import SdkOperation, input_argument

_IMPORTS = {
    "webrtc": ('import type * as WebRtc from "../transport/webrtc.ts";'),
    "http": 'import type { HttpOptions } from "../transport/http.ts";',
    "download": 'import { download, type HttpOptions } from "../transport/http.ts";',
    "path": 'import { path } from "../transport/url.ts";',
    "sse": 'import type * as Sse from "../transport/sse/index.ts";',
    "websocket": (
        'import type { WebSocketClient } from "../transport/websocket/client.ts";'
    ),
    "sockets": 'import { sockets } from "../transport/websocket/sockets.ts";',
}


def namespaces(
    tree: Namespace, features: Features, *, client_name: str
) -> dict[str, str]:
    imports = import_lines(["makeContext", "type ClientOptions"], "./context.ts")
    fields = []
    members = []
    result: dict[str, str] = {}
    root: Namespace = {}
    for namespace, methods in sorted(tree.items()):
        if isinstance(methods, SdkOperation):
            root[namespace] = methods
            fields.append(f'  readonly {namespace}: Root["{namespace}"];')
            members.append(f"    {namespace}: root.{namespace},")
        else:
            assert isinstance(methods, dict)
            api = client_class((namespace,))
            local = api if api != client_name else f"{api} as {api}Feature"
            imports += import_lines([local], f"./{namespace}/client.ts")
            name = local.split()[-1]
            fields.append(f"  readonly {namespace}: {name};")
            members.append(f"    {namespace}: new {name}(ctx),")
            _modules((namespace,), methods, result, features=features)
    if root:
        imports += import_lines(["Root"], "./operations.ts")
        result["src/operations.ts"] = _namespace((), root, features)
    result["src/client.ts"] = "\n".join(
        [
            *imports,
            "",
            f"export interface {client_name} extends AsyncDisposable {{",
            *fields,
            "  close(): Promise<void>;",
            "}",
            "",
            f"export function createClient(config: ClientOptions): {client_name} {{",
            "  const ctx = makeContext(config, createClient);",
            *(["  const root = new Root(ctx);"] if root else []),
            "  return {",
            *members,
            "    close: ctx.close,",
            "    [Symbol.asyncDispose]: ctx.close,",
            "  };",
            "}",
            "",
        ]
    )
    return result


def _modules(
    path: FeaturePath, node: Namespace, files: dict[str, str], *, features: Features
) -> None:
    files[f"src/{directory(path)}client.ts"] = _namespace(path, node, features)
    for name, child in _children(node):
        _modules((*path, name), child, files, features=features)


def _namespace(path: FeaturePath, methods: Namespace, features: Features) -> str:
    used: set[str] = set()
    classes: dict[str, list[str]] = {}
    _class(path, methods, classes=classes, used=used)
    if "download" in used:
        used.discard("http")
    context = ["Resource"]
    if "session" in used:
        context += ["SessionResource", "type WebSocketConnectOptions"]
    prefix = "../" * len(path) or "./"
    lines = import_lines(context, prefix + "context.ts")
    lines.extend(
        statement.replace("../", prefix)
        for module, statement in _IMPORTS.items()
        if module in used
    )
    lines += _model_imports(path, methods, features)
    handlers = sorted(name for name in used if name.startswith("with"))
    if handlers:
        lines += import_lines(handlers, "./errors.ts")
    classes_used = set(classes)
    for name, _ in _children(methods):
        child = client_class((*path, name))
        if child in classes_used:
            raise ClientNameError(
                f"Client class name collision at {child}; set operation-names"
            )
        classes_used.add(child)
        lines += import_lines([child], f"./{name}/client.ts")
    websocket_types = sorted(used & {"WebSocketRequestOptions", "WebSocketStream"})
    if websocket_types:
        lines += import_lines(
            websocket_types, prefix + "transport/websocket/core.ts", "import type"
        )
    for declaration in classes.values():
        lines += ["", *declaration]
    return "\n".join(lines) + "\n"


def _model_imports(path: FeaturePath, node: Namespace, features: Features) -> list[str]:
    names: set[str] = set()
    for operation in _local_operations(node):
        names.update(operation.models)
    return model_imports(path, names, features)


def model_imports(path: FeaturePath, names: Set[str], features: Features) -> list[str]:
    references: dict[str, set[str]] = defaultdict(set)
    for name in sorted(names):
        kind = "events" if name in features.events else "models"
        module = Module(features.owner(name), kind)
        local = client_type(name)
        if name != local and local in names:
            raise ClientNameError(f"Model import collision at {local}; set model-names")
        symbol = name if name == local else f"{name} as {local}"
        references[module.relative(path)].add(symbol)
    lines = []
    for source, symbols in sorted(references.items()):
        lines += import_lines(sorted(symbols), source, "import type")
    return lines


def _local_operations(node: Namespace) -> Iterator[SdkOperation]:
    for member in node.values():
        match member:
            case SdkOperation():
                yield member
            case SessionNamespace():
                yield from _local_operations(member.members)


def _children(node: Namespace) -> Iterator[tuple[str, Namespace]]:
    for name, member in sorted(node.items()):
        match member:
            case dict():
                yield name, member
            case SessionNamespace():
                yield from _children(member.members)


def _class(
    path: tuple[str, ...],
    node: Namespace,
    *,
    classes: dict[str, list[str]],
    used: set[str],
    name: str = "",
    base: str = "Resource",
) -> str:
    name = name or client_class(path)
    if name in classes:
        raise ClientNameError(
            f"Client class name collision at {name}; set operation-names"
        )
    lines = classes[name] = [f"export class {name} extends {base} {{"]
    children = {
        key: client_class((*path, key))
        for key, value in sorted(node.items())
        if isinstance(value, dict)
    }
    lines += [
        f"  readonly {key} = new {child}(this);" for key, child in children.items()
    ]
    for key, operation in sorted(node.items()):
        if isinstance(operation, SessionNamespace):
            operation = _connect(path, operation, classes=classes, used=used)
        elif not isinstance(operation, SdkOperation):
            continue
        used.update(operation.imports)
        if operation.problem_type:
            used.add(f"with{schema_name(key)}Errors")
        if len(lines) > 1:
            lines.append("")
        if doc := typescript_doc(operation.doc, "  "):
            lines += doc.rstrip("\n").split("\n")
        lines += _method(key, operation)
    lines.append("}")
    return name


def _connect(
    path: tuple[str, ...],
    session: SessionNamespace,
    *,
    classes: dict[str, list[str]],
    used: set[str],
) -> SdkOperation:
    name = client_class(path).removesuffix("Client") + "Session"
    _class(
        (*path, "session"),
        session.members,
        classes=classes,
        used=used,
        name=name,
        base="SessionResource",
    )
    connections: set[str] = set()
    variables: dict[str, str] = {}
    for operation in _session_operations(session.members):
        connections.update(filter(None, [operation.connection]))
        variables.update(operation.path_variables)
    connected: list[Any] = ["this", json.dumps(sorted(connections)), "options"]
    arguments = [Argument(text="options?: WebSocketConnectOptions")]
    if variables:
        fields = typescript_fields(variables, owner=".".join((*path, "connect")))
        inputs = [f"{fields[name]}: {kind}" for name, kind in variables.items()]
        arguments.insert(0, input_argument(inputs, required=True))
        values = {name: Code(text=f"input?.{fields[name]}") for name in variables}
        connected.append(values)
    opened = call("return Resource.connection", connected, BODY_INDENT)
    return SdkOperation(
        path=(*path, "connect"),
        source="",
        arguments=tuple(arguments),
        returns=f"Promise<{name}>",
        body=(
            call(
                opened.removesuffix(";") + ".then",
                [f"(c) => new {name}(c)"],
                BODY_INDENT,
            ),
        ),
        imports=frozenset({"session"}),
        doc="Open a session on a dedicated WebSocket connection.",
    )


def _session_operations(members: Namespace) -> Iterator[SdkOperation]:
    for member in members.values():
        match member:
            case SessionNamespace():
                yield from _session_operations(member.members)
            case SdkOperation():
                yield member
            case _:
                yield from _session_operations(member)


def client_class(path: tuple[str, ...]) -> str:
    return schema_name(path[-1]) + "Client" if path else "Root"


def _method(key: str, operation: SdkOperation) -> list[str]:
    arguments = operation.arguments
    prefix = f"  readonly {key} = "
    if operation.problem_type:
        prefix += f"with{schema_name(key)}Errors("
    returns = f": {operation.returns}" if operation.returns else ""
    if operation.download:
        prefix += "download("
        arguments = (Argument(text="stream: boolean"), *arguments)
        returns = ""
    returns += " => {"
    lines = [f"{prefix}({', '.join(a.text for a in arguments)}){returns}"]
    if arguments and not _fits(lines[0]):
        lines = [f"{prefix}("]
        for argument in arguments:
            comma = "" if argument.text.startswith("...") else ","
            if argument.wrapped and not _fits(f"    {argument.text}{comma}"):
                lines += [f"    {line}" for line in argument.wrapped]
                lines[-1] += comma
            else:
                lines.append(f"    {argument.text}{comma}")
        lines.append(f"  ){returns}")
    lines += [" " * BODY_INDENT + statement for statement in operation.body]
    closing = ")" * (bool(operation.problem_type) + operation.download)
    lines.append(f"  }}{closing};")
    return [_continued(line) for line in lines]


def _fits(line: str) -> bool:
    return "\n" not in line and len(line) <= WIDTH


def _continued(line: str) -> str:
    indent = line[: len(line) - len(line.lstrip())]
    return line.replace("\n", "\n" + indent)
