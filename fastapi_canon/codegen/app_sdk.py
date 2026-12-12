import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any

from fastapi_canon.codegen.generators import Rendering, TargetConfig
from fastapi_canon.codegen.http_contract import (
    Argument,
    SdkOperation,
    http_operations,
)
from fastapi_canon.codegen.problems import problem_runtime
from fastapi_canon.codegen.schema_emitter import typescript_doc
from fastapi_canon.codegen.sdk_models import SdkModels, require_discriminator_tags
from fastapi_canon.codegen.sdk_transports import Transports, render_transports
from fastapi_canon.codegen.typescript_layout import BODY_INDENT, WIDTH, call, literal
from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.codegen.writer import write_generated_files
from fastapi_canon.integrations.sse.codegen.names import identifier
from fastapi_canon.integrations.sse.codegen.openapi import resolve_ref

_MANIFEST = ".canon-app-sdk.json"
# Members of the generated classes' Resource base.
_RESOURCE_MEMBERS = frozenset({"http", "signal", "sse", "rpc", "media"})
# Members of the Session base of a dedicated connection's class.
_SESSION_MEMBERS = frozenset({"state", "closed", "close"})
_IMPORTS = {
    "models": 'import type * as M from "../models.js";',
    "http": 'import type { HttpOptions } from "../runtime/http.js";',
    "path": 'import { path, type HttpOptions } from "../runtime/http.js";',
    "sse": 'import type * as Sse from "../runtime/sse/index.js";',
    "rpc": 'import type { RpcClient } from "../runtime/rpc/client.js";',
    "rtc": 'import type * as Media from "../runtime/rtc/client.js";',
    "observe": 'import { observe } from "../runtime/observe.js";',
}
type Namespace = dict[str, SdkOperation | SessionNamespace | Namespace]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionNamespace:
    """Operations that share a dedicated connection, opened by ``connect()``."""

    members: Namespace


class AppSdkGenerator:
    """Generate a client for one Canon application."""

    contract = "openapi"
    optional_contracts = ("openrpc", "webrtc")
    settings: Mapping[str, frozenset[str]] = {
        "typescript": frozenset(
            {"package-name", "include-tags", "operation-names", "model-names"}
        ),
        "python": frozenset(
            {
                "package",
                "client-name",
                "python-http-client",
                "include-tags",
                "operation-names",
                "model-names",
            }
        ),
    }

    def render(
        self, target: TargetConfig, document: dict[str, Any], contracts: Path
    ) -> Rendering:
        return self.render_application(target, {"openapi": document}, contracts)

    def render_application(
        self, target: TargetConfig, documents: dict[str, Any], contracts: Path
    ) -> Rendering:
        documents = {
            **documents,
            "openapi": _selected(
                documents["openapi"], target.options.get("include-tags")
            ),
        }
        if target.language == "python":
            from fastapi_canon.codegen.python_sdk import python_files

            files = python_files(target, documents)
        else:
            files = _typescript_files(target, documents)
        files[_MANIFEST] = _json({"files": sorted([*files, _MANIFEST])})
        assert target.output is not None
        return Rendering(
            files=files,
            write=partial(
                write_generated_files,
                target.output,
                files,
                manifest=_MANIFEST,
                protect_unowned=True,
                remove_empty_directories=True,
            ),
        )


GENERATOR = AppSdkGenerator()


def _selected(document: dict[str, Any], tags: Any) -> dict[str, Any]:
    if not re.fullmatch(r"3\.[012]\.\d+(?:[-+].+)?", str(document.get("openapi", ""))):
        raise ValueError("The app SDK requires OpenAPI 3.0, 3.1 or 3.2")
    if tags is None:
        return document
    if (
        not isinstance(tags, list)
        or not tags
        or any(not isinstance(tag, str) or not tag for tag in tags)
        or len(set(tags)) != len(tags)
    ):
        raise ValueError("include-tags must contain unique nonempty OpenAPI tags")
    wanted = set(tags)
    found: set[str] = set()
    paths = {}
    for path, raw in document.get("paths", {}).items():
        item = {}
        for key, op in resolve_ref(document, raw).items():
            if isinstance(op, dict) and "responses" in op:
                matching = wanted.intersection(op.get("tags", []))
                if not matching:
                    continue
                found.update(matching)
            item[key] = op
        paths[path] = item
    if missing := wanted - found:
        raise ValueError("Unknown include-tags: " + ", ".join(sorted(missing)))
    return {**document, "paths": paths}


def _typescript_files(
    target: TargetConfig, documents: dict[str, Any]
) -> dict[str, str]:
    from fastapi_canon.codegen.templating import template_environment

    package = target.options.get("package-name", "app-client")
    if (
        not isinstance(package, str)
        or not re.fullmatch(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", package)
        or len(package) > 214
    ):
        raise ValueError(f"Invalid SDK package-name: {package!r}")
    documents = require_discriminator_tags(documents)
    models = SdkModels(documents, target.options.get("model-names", {}))
    types = SchemaTypes(documents["openapi"], models)
    transports = render_transports(documents, types)
    operations = [*http_operations(types), *transports.operations]
    tree = _namespace(operations, target.options.get("operation-names", {}))
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    files = {
        **transports.files,
        **_package(package),
        **_features(tree),
        "src/context.ts": env.get_template("app-context.ts.j2").render(
            flags=transports.flags
        ),
        "src/runtime/auth.ts": env.get_template("app-auth.ts").render(),
        "src/runtime/http-errors.ts": resource_files(
            "fastapi_canon.integrations.sse.codegen"
        )
        .joinpath("templates/errors.ts")
        .read_text(encoding="utf-8"),
        "src/runtime/http.ts": env.get_template("app-http.ts").render(),
        "src/runtime/problem.ts": problem_runtime("typescript"),
        "src/models.ts": types.definitions(),
        "src/index.ts": _index(documents, transports),
    }
    if "notifications" in transports.flags:
        files["src/runtime/observe.ts"] = env.get_template("app-observe.ts").render()
    return files


def _namespace(operations: list[SdkOperation], aliases: Any) -> Namespace:
    if not isinstance(aliases, dict):
        raise ValueError("operation-names must map contract IDs to dotted client names")
    sources = set()
    tree: Namespace = {}
    for operation in operations:
        source = operation.source
        if source in sources:
            raise ValueError(f"Duplicate operation ID: {source}")
        sources.add(source)
        path = operation.path
        if source in aliases:
            value = aliases[source]
            if not isinstance(value, str) or not all(
                re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$]*", p) for p in value.split(".")
            ):
                raise ValueError(f"Invalid client name for {source}: {value!r}")
            path = tuple(value.split("."))
        if (
            len(path) < 2
            or path[0] == "close"
            or any(
                part in {"__proto__", "prototype", "constructor", "then"}
                for part in path
            )
            or not _RESOURCE_MEMBERS.isdisjoint(path[1:])
        ):
            raise ValueError(
                f"Reserved or ungrouped client path for {source}: {'.'.join(path)}"
            )
        node = tree
        local = path
        if root := operation.session:
            if (
                len(path) <= len(root)
                or path[: len(root)] != root
                or path[len(root)] in _SESSION_MEMBERS
            ):
                raise ValueError(
                    f"Session operation {source} must stay inside "
                    f"{'.'.join(root)}, without a state, closed or close "
                    f"member: {'.'.join(path)}"
                )
            node = _descend(tree, root, path=path, source=source)
            session = node.setdefault("connect", SessionNamespace(members={}))
            if not isinstance(session, SessionNamespace):
                raise ValueError(
                    f"Client member collision at {'.'.join(root)}.connect ({source})"
                )
            node, local = session.members, path[len(root) :]
        node = _descend(node, local[:-1], path=path, source=source)
        if local[-1] in node:
            raise ValueError(
                f"Client member collision at {'.'.join(path)} ({source}); set operation-names"
            )
        node[local[-1]] = operation
    if missing := aliases.keys() - sources:
        raise ValueError("Unknown operation-names: " + ", ".join(sorted(missing)))
    if len({k.casefold() for k in tree}) != len(tree):
        raise ValueError(
            "Client feature directory names collide on a case-insensitive filesystem"
        )
    return tree


def _descend(
    node: Namespace, parts: tuple[str, ...], *, path: tuple[str, ...], source: str
) -> Namespace:
    for part in parts:
        child = node.setdefault(part, {})
        if not isinstance(child, dict):
            raise ValueError(
                f"Client namespace collision at {'.'.join(path)} ({source})"
            )
        node = child
    return node


def _features(tree: Namespace) -> dict[str, str]:
    imports = _import(["makeContext", "type ClientOptions"], "./context.js")
    fields = []
    members = []
    result = {}
    for feature, methods in sorted(tree.items()):
        assert isinstance(methods, dict)
        api = _class_name((feature,))
        imports += _import([api], f"./features/{feature}.js")
        fields.append(f"  readonly {feature}: {api};")
        members.append(f"    {feature}: new {api}(ctx),")
        result[f"src/features/{feature}.ts"] = _feature(feature, methods)
    result["src/client.ts"] = "\n".join(
        [
            *imports,
            "",
            "export interface Client {",
            *fields,
            "  close(): Promise<void>;",
            "}",
            "",
            "export function createClient(config: ClientOptions): Client {",
            "  const ctx = makeContext(config);",
            "  return {",
            *members,
            "    close: ctx.close,",
            "  };",
            "}",
            "",
        ]
    )
    return result


def _feature(feature: str, methods: Namespace) -> str:
    """Render one class per namespace of a feature, like the Python client."""
    used: set[str] = set()
    classes: dict[str, list[str]] = {}
    _class((feature,), methods, classes=classes, used=used)
    if "path" in used:
        used.discard("http")  # The path import also names HttpOptions.
    context = ["Resource"]
    if "session" in used:
        context += ["Session", "type RpcConnectOptions"]
    lines = _import(context, "../context.js")
    lines.extend(statement for module, statement in _IMPORTS.items() if module in used)
    rpc_types = sorted(used & {"RpcRequestOptions", "RpcStream"})
    if rpc_types:
        lines += _import(rpc_types, "../runtime/rpc/core.js", "import type")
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
        raise ValueError(f"Client class name collision at {name}; set operation-names")
    # Reserve the position so a class precedes its nested namespaces.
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
    """Render the session class and the method that opens its connection."""
    name = _class_name(path).removesuffix("Api") + "Session"
    _class(
        (*path, "session"),
        session.members,
        classes=classes,
        used=used,
        name=name,
        base="Session",
    )
    return SdkOperation(
        path=(*path, "connect"),
        source="",
        arguments=(Argument(text="options?: RpcConnectOptions"),),
        returns=f"Promise<{name}>",
        body=(
            call(
                "return Resource.connection(this, options).then",
                [f"(c) => new {name}(c)"],
                BODY_INDENT,
            ),
        ),
        imports=frozenset({"session"}),
        doc="Open a session on a dedicated RPC connection.",
    )


def _class_name(path: tuple[str, ...]) -> str:
    return "".join(part[:1].upper() + part[1:] for part in path) + "Api"


def _method(key: str, operation: SdkOperation) -> list[str]:
    """Lay out a class method, wrapping its parameters like Prettier."""
    arguments = operation.arguments
    # Without a declared return type, TypeScript infers it from the body.
    returns = f": {operation.returns} {{" if operation.returns else " {"
    lines = [f"  {key}({', '.join(a.text for a in arguments)}){returns}"]
    if arguments and not _fits(lines[0]):
        lines = [f"  {key}("]
        for argument in arguments:
            # A rest parameter cannot take a trailing comma.
            comma = "" if argument.text.startswith("...") else ","
            if argument.wrapped and not _fits(f"    {argument.text}{comma}"):
                lines += [f"    {line}" for line in argument.wrapped]
                lines[-1] += comma
            else:
                lines.append(f"    {argument.text}{comma}")
        lines.append(f"  ){returns}")
    lines += [" " * BODY_INDENT + statement for statement in operation.body]
    lines.append("  }")
    return [_continued(line) for line in lines]


def _fits(line: str) -> bool:
    return "\n" not in line and len(line) <= WIDTH


def _continued(line: str) -> str:
    """Indent a multi-line part's later lines from the line where it starts."""
    indent = line[: len(line) - len(line.lstrip())]
    return line.replace("\n", "\n" + indent)


def _index(documents: dict[str, Any], transports: Transports) -> str:
    rpc = "rpc" in transports.flags
    lines = [
        'export { createClient, type Client } from "./client.js";',
        *_import(
            ["ClientOptions", *(["RpcConnectOptions"] if rpc else [])],
            "./context.js",
            "export type",
        ),
        *_import(
            ["ClientAuth", "AuthContext", "AuthCredentials"],
            "./runtime/auth.js",
            "export type",
        ),
        'export type * from "./models.js";',
        'export { HttpError, type HttpOptions } from "./runtime/http.js";',
        *_import(
            ["ProblemError", "ProtocolError", "problemFrom", "type Problem"],
            "./runtime/problem.js",
            "export",
        ),
    ]
    if rpc:
        lines.append('export { RpcClientError } from "./runtime/rpc/index.js";')
    if "rtc" in transports.flags:
        lines.append('export { RtcError } from "./runtime/rtc/runtime.js";')
    codes: dict[str, str] = {}
    for kind in ("openapi", "openrpc"):
        schemas = documents.get(kind, {}).get("components", {}).get("schemas", {})
        for schema in schemas.values():
            if (
                not isinstance(schema, dict)
                or schema.get("x-canon-problem") is not True
            ):
                continue
            props = schema.get("properties", {})
            code = props.get("code", {})
            uri = props.get("type", {})
            if not isinstance(code, dict) or not isinstance(uri, dict):
                continue
            code = code.get("const")
            if not isinstance(code, str) or not isinstance(uri.get("const"), str):
                continue
            name = identifier(code)
            if codes.setdefault(name, code) != code:
                raise ValueError(f"Problem codes collide at {name}")
    declaration = "export const problemCodes = "
    room = WIDTH - len(declaration + " as const;")
    codes = dict(sorted(codes.items()))
    lines.append(declaration + literal(codes, 0, room) + " as const;")
    return "\n".join(lines) + "\n"


def _package(name: str) -> dict[str, str]:
    return {
        "package.json": _json(
            {
                "name": name,
                "version": "0.0.0",
                "private": True,
                "type": "module",
                "exports": {".": "./dist/index.js", "./models": "./dist/models.js"},
                "scripts": {"build": "tsc -p tsconfig.json"},
                "devDependencies": {"typescript": "~6.0.3"},
            }
        ),
        "tsconfig.json": _json(
            {
                "compilerOptions": {
                    "module": "NodeNext",
                    "target": "ES2022",
                    "lib": ["ES2022", "DOM", "DOM.Iterable", "ESNext.Disposable"],
                    "strict": True,
                    "rootDir": "src",
                    "outDir": "dist",
                    "declaration": True,
                    "noEmitOnError": True,
                },
                "include": ["src/**/*.ts"],
            }
        ),
    }


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def _import(names: list[str], module: str, statement: str = "import") -> list[str]:
    line = f'{statement} {{ {", ".join(names)} }} from "{module}";'
    if len(line) <= WIDTH or len(names) == 1:
        return [line]
    return [
        f"{statement} {{",
        *(f"  {name}," for name in names),
        f'}} from "{module}";',
    ]
