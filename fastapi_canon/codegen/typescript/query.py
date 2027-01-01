import json
import re
from collections.abc import Sequence
from functools import partial

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.features import FeaturePath, Features, directory
from fastapi_canon.codegen.schema_emitter import typescript_doc
from fastapi_canon.codegen.templating import template_environment

from .layout import WIDTH, Argument, arrow, call
from .modules import import_lines
from .namespace import Namespace
from .namespaces import client_class, model_imports
from .operations import QueryCall, SdkOperation, input_argument

MODULE = "query"
PEER = "@tanstack/query-core"
PEER_RANGE = "^5.0.0"
_KINDS = ("keys", "queries", "mutations")


def query_files(
    tree: Namespace, features: Features, *, client_name: str
) -> dict[str, str]:
    if isinstance(tree.get(MODULE), dict):
        raise ClientNameError(
            f"Namespace {MODULE} collides with the TanStack Query module; set "
            "operation-names"
        )
    environment = template_environment("fastapi_canon.codegen", trim_blocks=True)
    runtime = environment.get_template("app-query.ts").render()
    files = {f"src/transport/{MODULE}.ts": runtime}
    _module((), tree, files, features=features, client=client_name)
    return files


def _module(
    path: FeaturePath,
    node: Namespace,
    files: dict[str, str],
    *,
    features: Features,
    client: str,
) -> list[str]:
    entries = _Entries(path)
    for member, value in sorted(node.items()):
        if isinstance(value, dict):
            nested = (*path, member)
            exported = _module(nested, value, files, features=features, client=client)
            entries.child(member, exported)
    for member, value in sorted(node.items()):
        match value:
            case SdkOperation(query=QueryCall() as shape, doc=doc):
                entries.operation(member, shape, doc)
    present = entries.present
    if path and not present:
        return present
    owner = client_class(path) if path else client
    lines = _imports(path, entries, owner=owner, features=features)
    lines += entries.declarations(owner)
    if not path:
        lines += ["", *_factory(present, client)]
    files[f"src/{directory(path)}{MODULE}.ts"] = "\n".join(lines) + "\n"
    return present


class _Entries:
    def __init__(self, path: FeaturePath) -> None:
        self.path = path
        self._blocks: dict[str, list[str]] = {kind: [] for kind in _KINDS}
        self.imports: list[str] = []
        self.models: set[str] = set()
        self.kinds: set[str] = set()
        self.keyed: set[str] = set()

    @property
    def present(self) -> list[str]:
        return [kind for kind in _KINDS if self._blocks[kind]]

    def operation(self, member: str, shape: QueryCall, doc: str) -> None:
        self.kinds.add(shape.kind)
        self.models.update(shape.models)
        if shape.kind == "mutation":
            self._document("mutations", doc)
            self._blocks["mutations"] += _mutation(member, shape)
            return
        self.keyed.add(member)
        self._blocks["keys"] += _key(self.path, member, shape)
        self._document("queries", doc)
        self._blocks["queries"] += _query(_export(self.path, "keys"), member, shape)

    def child(self, member: str, exported: Sequence[str]) -> None:
        names = {kind: _export((*self.path, member), kind) for kind in exported}
        for kind, name in names.items():
            bound = name if kind == "keys" else f"{name}(api.{member})"
            self._blocks[kind].append(f"  {member}: {bound},")
        if "keys" in names:
            self.keyed.add(member)
        if names:
            self.imports += import_lines(
                sorted(names.values()), f"./{member}/{MODULE}.ts"
            )

    def declarations(self, owner: str) -> list[str]:
        lines = []
        for kind in self.present:
            declaration = f"const {_export(self.path, kind)} = "
            if self.path:
                declaration = "export " + declaration
            if kind == "keys":
                lines += ["", declaration + "{", *self._keys(), "};"]
            else:
                declaration += f"(api: {owner}) => ({{"
                lines += ["", declaration, *self._blocks[kind], "});"]
        return lines

    def _document(self, kind: str, doc: str) -> None:
        block = self._blocks[kind]
        if block:
            block.append("")
        block += typescript_doc(doc, "  ").splitlines()

    def _keys(self) -> list[str]:
        if not self.path:
            return self._blocks["keys"]
        if "all" in self.keyed:
            raise ClientNameError(
                f"{'.'.join((*self.path, 'all'))} collides with the key of its "
                "namespace; set operation-names"
            )
        return [f"  all: key({_literal(self.path)}),", *self._blocks["keys"]]


def _imports(
    path: FeaturePath, entries: _Entries, *, owner: str, features: Features
) -> list[str]:
    prefix = "../" * len(path) or "./"
    lines = []
    if "mutation" in entries.kinds:
        lines.append(f'import type {{ HttpOptions }} from "{prefix}transport/http.ts";')
    helpers = []
    if entries.keyed and (path or "query" in entries.kinds):
        helpers.append("key")
    if "query" in entries.kinds:
        helpers += ["query", "type QueryHttpOptions"]
    if helpers:
        lines += import_lines(helpers, f"{prefix}transport/{MODULE}.ts")
    lines += import_lines([owner], "./client.ts", "import type")
    lines += model_imports(path, entries.models, features)
    lines += entries.imports
    if not path:
        lines += [
            "",
            f'export type {{ QueryHttpOptions }} from "./transport/{MODULE}.ts";',
        ]
    return lines


def _factory(present: Sequence[str], client: str) -> list[str]:
    members = []
    for kind in ("queries", "mutations"):
        bound = f"{kind}(api)" if kind in present else "{}"
        members.append(f"{kind}: {bound}")
    members.append("keys" if "keys" in present else "keys: {}")
    return [
        "/** Query and mutation options for TanStack Query, bound to one client. */",
        f"export function createQueryOptions(api: {client}) {{",
        f"  return {{ {', '.join(members)} }};",
        "}",
    ]


def _key(path: FeaturePath, member: str, shape: QueryCall) -> list[str]:
    literal = _literal((*path, member))
    if not shape.fields:
        body = partial(_call, "key", [literal])
        return arrow("  ", f"{member}: ", [], body=body)
    fields = [re.sub(r"\??:", "?:", field, count=1) for field in shape.fields]
    narrowed = Argument(
        text=f"filter?: {{ {'; '.join(fields)} }}",
        wrapped=("filter?: {", *(f"  {field};" for field in fields), "}"),
    )
    body = partial(_call, "key", [literal, "filter"])
    return arrow("  ", f"{member}: ", [narrowed], body=body)


def _query(keys: str, member: str, shape: QueryCall) -> list[str]:
    arguments = _input(shape)
    given = "input" if arguments else ""
    sent = ", ".join(filter(None, [given, "{ ...options, signal }"]))
    body = partial(_fetch, f"{keys}.{member}({given})", f"api.{member}({sent})")
    options = Argument(text="options?: QueryHttpOptions")
    return arrow("  ", f"{member}: ", [*arguments, options], body=body)


def _mutation(member: str, shape: QueryCall) -> list[str]:
    arguments = _input(shape)
    sent = ["input", "options"] if arguments else ["options"]
    body = partial(_call, f"api.{member}", sent)
    return [
        f"  {member}: (options?: HttpOptions) => ({{",
        *arrow("    ", "mutationFn: ", arguments, body=body),
        "  }),",
    ]


def _input(shape: QueryCall) -> list[Argument]:
    if not shape.fields:
        return []
    return [input_argument(list(shape.fields), required=shape.required)]


def _fetch(keys: str, request: str, level: int) -> list[str]:
    flat = f"query({keys}, (signal) => {request})"
    if level + len(flat) < WIDTH:
        return [flat]
    return [f"query({keys}, (signal) =>", f"  {request},", ")"]


def _call(callee: str, arguments: Sequence[str], level: int) -> list[str]:
    return call(callee, arguments, level).removesuffix(";").split("\n")


def _export(path: FeaturePath, kind: str) -> str:
    return path[-1] + kind.capitalize() if path else kind


def _literal(path: FeaturePath) -> str:
    return json.dumps(list(path), ensure_ascii=False)
