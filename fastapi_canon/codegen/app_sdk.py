import json
import re
from collections.abc import Mapping
from functools import partial
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any

from fastapi_canon.codegen.generators import Rendering, TargetConfig
from fastapi_canon.codegen.http_contract import SdkOperation, http_operations
from fastapi_canon.codegen.problems import problem_runtime
from fastapi_canon.codegen.schema_emitter import typescript_doc
from fastapi_canon.codegen.sdk_models import SdkModels
from fastapi_canon.codegen.sdk_transports import Transports, render_transports
from fastapi_canon.codegen.typescript_schema import SchemaTypes
from fastapi_canon.codegen.writer import write_generated_files
from fastapi_canon.integrations.sse.codegen.names import identifier

_MANIFEST = ".canon-app-sdk.json"
_IMPORTS = {
    "models": 'import type * as M from "../models.js";',
    "http": 'import type { HttpOptions } from "../runtime/http.js";',
    "sse": 'import type { RequestOptions as StreamOptions } from "../runtime/sse/transport/sse.js";',
    "rpc": 'import type { RpcClient } from "../runtime/rpc/client.js";',
    "rtc": 'import type * as Media from "../runtime/rtc/client.js";',
    "observe": 'import { observe } from "../runtime/observe.js";',
}
type Namespace = dict[str, SdkOperation | Namespace]


class AppSdkGenerator:
    """Generate an installable TypeScript client for one Canon application."""

    contract = "openapi"
    optional_contracts = ("openrpc", "webrtc")
    settings: Mapping[str, frozenset[str]] = {
        "typescript": frozenset({"package-name", "operation-names", "model-names"})
    }

    def render(
        self, target: TargetConfig, document: dict[str, Any], contracts: Path
    ) -> Rendering:
        return self.render_application(target, {"openapi": document}, contracts)

    def render_application(
        self, target: TargetConfig, documents: dict[str, Any], contracts: Path
    ) -> Rendering:
        from fastapi_canon.codegen.templating import template_environment

        package = target.options.get("package-name", "app-client")
        if (
            not isinstance(package, str)
            or not re.fullmatch(
                r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", package
            )
            or len(package) > 214
        ):
            raise ValueError(f"Invalid SDK package-name: {package!r}")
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
            files["src/runtime/observe.ts"] = env.get_template(
                "app-observe.ts"
            ).render()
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
        ):
            raise ValueError(
                f"Reserved or ungrouped client path for {source}: {'.'.join(path)}"
            )
        node = tree
        for part in path[:-1]:
            child = node.setdefault(part, {})
            if isinstance(child, SdkOperation):
                raise ValueError(
                    f"Client namespace collision at {'.'.join(path)} ({source})"
                )
            node = child
        if path[-1] in node:
            raise ValueError(
                f"Client member collision at {'.'.join(path)} ({source}); set operation-names"
            )
        node[path[-1]] = operation
    if missing := aliases.keys() - sources:
        raise ValueError("Unknown operation-names: " + ", ".join(sorted(missing)))
    if len({k.casefold() for k in tree}) != len(tree):
        raise ValueError(
            "Client feature directory names collide on a case-insensitive filesystem"
        )
    return tree


def _features(tree: Namespace) -> dict[str, str]:
    imports = ['import { makeContext, type ClientOptions } from "./context.js";']
    fields = []
    members = []
    result = {}
    for feature, methods in sorted(tree.items()):
        assert isinstance(methods, dict)
        factory = f"create_{feature}"
        imports.append(
            f'import {{ createApi as {factory} }} from "./features/api-{feature}.js";'
        )
        fields.append(f"  readonly {feature}: ReturnType<typeof {factory}>;")
        members.append(f"    {feature}: {factory}(ctx),")
        declarations: dict[str, Any] = {}
        used: set[str] = set()
        expressions = _object(methods, 2, declarations=declarations, used=used)
        lines = ['import type { Context } from "../context.js";']
        lines.extend(
            statement for module, statement in _IMPORTS.items() if module in used
        )
        if declarations:
            lines.extend(
                [
                    "",
                    "const operations = "
                    + json.dumps(declarations, indent=2, sort_keys=True)
                    + " as const;",
                ]
            )
        lines.extend(
            [
                "",
                "export function createApi(ctx: Context) {",
                "  return " + expressions + ";",
                "}",
            ]
        )
        result[f"src/features/api-{feature}.ts"] = "\n".join(lines) + "\n"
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


def _object(
    node: Namespace, indent: int, *, declarations: dict[str, Any], used: set[str]
) -> str:
    fields = []
    inner = " " * (indent + 2)
    for key, value in sorted(node.items()):
        if isinstance(value, dict):
            expr = _object(value, indent + 2, declarations=declarations, used=used)
        else:
            expr = value.expression
            used.update(value.imports)
            fields.append(typescript_doc(value.doc, inner).rstrip("\n"))
            if value.descriptor is not None:
                declarations[value.source] = value.descriptor
        fields.append(f"{inner}{key}: {expr},")
    return "{\n" + "\n".join(filter(None, fields)) + "\n" + " " * indent + "}"


def _index(documents: dict[str, Any], transports: Transports) -> str:
    lines = [
        'export { createClient, type Client } from "./client.js";',
        'export type { ClientOptions } from "./context.js";',
        'export type { ClientAuth, AuthContext, AuthCredentials } from "./runtime/auth.js";',
        'export type * from "./models.js";',
        'export { HttpError, type HttpOptions } from "./runtime/http.js";',
        'export { ProblemError, ProtocolError, problemFrom, type Problem } from "./runtime/problem.js";',
    ]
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
    lines.append(
        "export const problemCodes = "
        + json.dumps(codes, sort_keys=True)
        + " as const;"
    )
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
                "devDependencies": {"typescript": "~5.9.3"},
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
