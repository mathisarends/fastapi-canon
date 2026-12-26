import json
from collections.abc import Iterator, Sequence
from typing import Any

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.identifiers import typescript_fields
from fastapi_canon.codegen.schema_emitter import typescript_doc

from .layout import BODY_INDENT, WIDTH, Code, call
from .namespace import Namespace, SessionNamespace
from .operations import Argument, SdkOperation, input_argument

_IMPORTS = {
    "problems": 'import { operations } from "../problems.js";',
    "webrtc": (
        'import type { ViewerOptions, ViewerSession } from "../runtime/webrtc.js";'
    ),
    "models": 'import type * as M from "../models.js";',
    "http": 'import type { HttpOptions } from "../runtime/http.js";',
    "path": 'import { path } from "../runtime/url.js";',
    "sse": 'import type * as Sse from "../runtime/sse/index.js";',
    "websocket": (
        'import type { WebSocketClient } from "../runtime/websocket/client.js";'
    ),
    "sockets": 'import { sockets } from "../runtime/websocket/sockets.js";',
}


def namespaces(tree: Namespace, *, client_name: str) -> dict[str, str]:
    imports = import_lines(["makeContext", "type ClientOptions"], "./context.js")
    fields = []
    members = []
    result = {}
    root: Namespace = {}
    for namespace, methods in sorted(tree.items()):
        if isinstance(methods, SdkOperation):
            root[namespace] = methods
            fields.append(f'  readonly {namespace}: Root["{namespace}"];')
            bind = "" if methods.problem_type else ".bind(root)"
            members.append(f"    {namespace}: root.{namespace}{bind},")
        else:
            assert isinstance(methods, dict)
            api = _class_name((namespace,))
            if api == client_name:
                raise ClientNameError(
                    f"TypeScript namespace collides with client-name: {api}"
                )
            imports += import_lines([api], f"./namespaces/{namespace}.js")
            fields.append(f"  readonly {namespace}: {api};")
            members.append(f"    {namespace}: new {api}(ctx),")
            result[f"src/namespaces/{namespace}.ts"] = _namespace((namespace,), methods)
    if root:
        imports += import_lines(["Api as Root"], "./namespaces/_root.js")
        result["src/namespaces/_root.ts"] = _namespace((), root)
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


def _namespace(path: tuple[str, ...], methods: Namespace) -> str:
    used: set[str] = set()
    classes: dict[str, list[str]] = {}
    _class(path, methods, classes=classes, used=used)
    context = ["Resource"]
    if "session" in used:
        context += ["Session", "type WebSocketConnectOptions"]
    lines = import_lines(context, "../context.js")
    lines.extend(statement for module, statement in _IMPORTS.items() if module in used)
    websocket_types = sorted(used & {"WebSocketRequestOptions", "WebSocketStream"})
    if websocket_types:
        lines += import_lines(
            websocket_types, "../runtime/websocket/core.js", "import type"
        )
    for declaration in classes.values():
        lines += ["", *declaration]
    return "\n".join(lines) + "\n"


def _class(
    path: tuple[str, ...],
    node: Namespace,
    *,
    classes: dict[str, list[str]],
    used: set[str],
    name: str = "",
    base: str = "Resource",
) -> str:
    name = name or _class_name(path)
    if name in classes:
        raise ClientNameError(
            f"Client class name collision at {name}; set operation-names"
        )
    lines = classes[name] = [f"export class {name} extends {base} {{"]
    children = {
        key: _class((*path, key), value, classes=classes, used=used)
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
            used.add("problems")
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
    name = _class_name(path).removesuffix("Api") + "Session"
    _class(
        (*path, "session"),
        session.members,
        classes=classes,
        used=used,
        name=name,
        base="Session",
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


def _class_name(path: tuple[str, ...]) -> str:
    return "".join(part[:1].upper() + part[1:] for part in path) + "Api"


def _method(key: str, operation: SdkOperation) -> list[str]:
    arguments = operation.arguments
    prefix = (
        f"  readonly {key} = Object.assign(" if operation.problem_type else f"  {key}"
    )
    returns = f": {operation.returns}" if operation.returns else ""
    returns += " => {" if operation.problem_type else " {"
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
    if operation.problem_type:
        lines.append(f"  }}, {{ problemFrom: operations.{operation.problem_type} }});")
    else:
        lines.append("  }")
    return [_continued(line) for line in lines]


def _fits(line: str) -> bool:
    return "\n" not in line and len(line) <= WIDTH


def _continued(line: str) -> str:
    indent = line[: len(line) - len(line.lstrip())]
    return line.replace("\n", "\n" + indent)


def import_lines(
    names: Sequence[str], module: str, statement: str = "import"
) -> list[str]:
    line = f'{statement} {{ {", ".join(names)} }} from "{module}";'
    if len(line) <= WIDTH or len(names) == 1:
        return [line]
    return [
        f"{statement} {{",
        *(f"  {name}," for name in names),
        f'}} from "{module}";',
    ]
