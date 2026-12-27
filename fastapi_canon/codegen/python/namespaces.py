import keyword
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import NamedTuple

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.features import FeaturePath, directory
from fastapi_canon.codegen.identifiers import python_identifier, schema_name
from fastapi_canon.codegen.models import AUTH_TYPES
from fastapi_canon.codegen.operations import SdkOperations
from fastapi_canon.codegen.templating import python_import

from .declarations import Declarations
from .http import NAMESPACE_IMPORTS, PythonMethod, mapping, python_string

type _Namespace = dict[str, PythonMethod | _Namespace]
_SESSION = frozenset({"state", "closed", "aclose"})
_CONNECT_PARAMETERS = frozenset({"self", "reconnect", "on_state_change"})
_RESERVED = frozenset(
    {
        "Context",
        *AUTH_TYPES,
        "DEFAULT",
        "Http",
        "Timeout",
        "ConnectionName",
        "ClientConnection",
        "StreamClient",
        "WebSocketClient",
        "WebSocketOptions",
        "WebSocketAdapter",
        "WebSocketStateHandler",
        "WebRTCClient",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class NamespaceModules:
    root: bool
    classes: Mapping[str, str]
    files: Mapping[str, str]


def namespace_modules(
    tree: _Namespace, models: Declarations, *, client: str
) -> NamespaceModules:
    namespaces = {}
    files: dict[str, str] = {}
    root: _Namespace = {}
    for namespace, members in sorted(tree.items()):
        if isinstance(members, PythonMethod):
            root[namespace] = members
        else:
            namespaces[namespace] = _write_client(
                (namespace,), members, models, files=files
            )
    if root:
        files["operations.py"] = _module((), root, models).contents
    if client in _RESERVED:
        raise ClientNameError(f"Reserved Python SDK client-name: {client}")
    if len(set(namespaces.values())) != len(namespaces):
        raise ClientNameError("Python namespace class names collide")
    return NamespaceModules(root=bool(root), classes=namespaces, files=files)


def _write_client(
    path: FeaturePath,
    members: _Namespace,
    models: Declarations,
    *,
    files: dict[str, str],
    session: bool = False,
) -> str:
    module = _module(path, members, models, session=session)
    files[directory(path) + "client.py"] = module.contents
    for name, child in members.items():
        match child:
            case _SessionNamespace():
                for key, group in child.items():
                    if isinstance(group, dict):
                        _write_client(
                            (*path, key), group, models, files=files, session=True
                        )
            case dict():
                _write_client(
                    (*path, name), child, models, files=files, session=session
                )
    return module.name


class _Module(NamedTuple):
    name: str
    contents: str


def _module(
    path: FeaturePath,
    members: _Namespace,
    models: Declarations,
    *,
    session: bool = False,
) -> _Module:
    classes: dict[str, list[str]] = {}
    imports = _NamespaceImports()
    if session:
        imports.used.add("websocket")
    name = _class(path, members, classes, imports=imports, session=session)
    contents = imports.render(path, models) + "".join(
        "\n\n" + "\n".join(lines) + "\n" for lines in classes.values()
    )
    return _Module(name, contents)


class _NamespaceImports:
    def __init__(self) -> None:
        self.used = {"TYPE_CHECKING"}
        self.children: dict[str, str] = {}
        self.models: set[str] = set()
        self.forms: set[str] = set()
        self.annotations: dict[str, set[str]] = {}

    def add(self, method: PythonMethod) -> None:
        self.used.update(method.imports)
        self.models.update(method.models)
        if method.form:
            self.forms.add(method.form)
        for module, names in method.annotations.items():
            shared = names & set(NAMESPACE_IMPORTS.get(module, ()))
            self.used.update(shared)
            if names - shared:
                self.annotations.setdefault(module, set()).update(names - shared)

    def render(self, path: FeaturePath, declarations: Declarations) -> str:
        root = "." * (len(path) + 1)
        lines = ["from __future__ import annotations", ""]
        if "builtins" in self.used:
            lines.append("import builtins as _builtins")
        local = []
        if "_models" in self.used:
            local.append(f"from {root}transport import contracts as _models")
        if self.forms:
            local.append(python_import(".forms", sorted(self.forms)))
        for module, names in NAMESPACE_IMPORTS.items():
            selected = [name for name in names if name in self.used]
            if not selected:
                continue
            if module == "pydantic":
                lines.append("")
            if module.startswith("."):
                local.append(python_import(root + "transport" + module, selected))
            else:
                lines.append(python_import(module, selected))
        if "_parameter" in self.used:
            local.append(f"from {root}transport.options import parameter as _parameter")
        local.extend(declarations.imports(path, self.models))
        local.extend(
            f"from .{key} import {name}" for key, name in self.children.items()
        )
        if local:
            lines.extend(["", *local])
        lines.extend(self._type_imports(root))
        return "\n".join(lines) + "\n"

    def _type_imports(self, root: str) -> list[str]:
        lines = ["", "if TYPE_CHECKING:"]
        if "sessions" in self.used:
            lines.extend(["    from asyncio import Future", ""])
        for module, names in sorted(self.annotations.items()):
            source = module.replace("..websocket", root + "transport")
            statement = python_import(source, sorted(names)).replace(
                "models as _socket_models", "contracts as _socket_models"
            )
            lines.append("    " + statement.replace("\n", "\n    "))
        if "websocket" in self.used:
            lines.append(f"    from {root}transport.websocket import WebSocketClient")
        else:
            lines.append(f"    from {root}context import Context")
        if "sessions" in self.used:
            lines.append(
                f"    from {root}transport.websocket import "
                "WebSocketClient, WebSocketConnectionState"
            )
            lines.append(
                f"    from {root}transport.websocket.client import "
                "WebSocketStateHandler"
            )
        return lines


class _SessionNamespace(dict[str, PythonMethod | _Namespace]):
    pass


def namespaces(methods: list[PythonMethod], names: SdkOperations) -> _Namespace:
    tree: _Namespace = {}
    for method in methods:
        source = method.source
        path = names.resolve(source, method.path, method.session).path
        name = ".".join(path)
        if path[0] == "aclose" or any(
            not part.isidentifier() or keyword.iskeyword(part) or part.startswith("_")
            for part in path
        ):
            raise ClientNameError(f"Invalid Python client name for {source}: {name!r}")
        if root := method.session:
            if (
                len(path) <= len(root)
                or path[: len(root)] != root
                or path[len(root)] in _SESSION
            ):
                raise ClientNameError(f"Invalid session operation {source}: {name!r}")
            path = (*root, "connect", *path[len(root) :])
        node = tree
        for index, part in enumerate(path[:-1]):
            dedicated = bool(method.session) and index == len(method.session)
            child = node.setdefault(part, _SessionNamespace() if dedicated else {})
            if (
                not isinstance(child, dict)
                or isinstance(child, _SessionNamespace) != dedicated
            ):
                raise ClientNameError(f"Client namespace collision at {name}")
            node = child
        if path[-1] in node:
            raise ClientNameError(
                f"Client member collision at {name} ({source}); set operation-names"
            )
        node[path[-1]] = method
        if method.url:
            names.reserve(name + "_url", source)
            node[path[-1] + "_url"] = method.url
    directories = [name for name, value in tree.items() if isinstance(value, dict)]
    folded = {name.casefold() for name in directories}
    if len(folded) != len(directories):
        raise ClientNameError(
            "Python namespace files collide on a case-insensitive filesystem"
        )
    return tree


def _class(  # noqa: C901, PLR0912 -- renders one file from top to bottom
    path: tuple[str, ...],
    members: _Namespace,
    classes: dict[str, list[str]],
    *,
    imports: _NamespaceImports,
    session: bool = False,
) -> str:
    dedicated_namespace = isinstance(members, _SessionNamespace)
    parts = path[:-1] if dedicated_namespace else path
    suffix = "Session" if dedicated_namespace else "Client"
    name = schema_name(parts[-1]) + suffix if parts else "Operations"
    if name in classes:
        raise ClientNameError(f"Python client class name collision at {name}")
    arg = "websocket" if session else "ctx"
    param = "websocket: WebSocketClient" if session else "ctx: Context"
    lines = classes[name] = [
        f"class {name}:",
        f"    def __init__(self, {param}) -> None:",
    ]
    if dedicated_namespace:
        lines.append("        self._websocket = websocket")
    operations = [item for item in members.values() if isinstance(item, PythonMethod)]
    if any(item.verb for item in operations):
        lines.append("        self._http = ctx.http")
    if any(item.socket or item.webrtc for item in operations):
        lines.append("        self._ctx = ctx")
    methods: list[str] = []
    for key, entry in sorted(members.items()):
        if isinstance(entry, dict):
            dedicated = isinstance(entry, _SessionNamespace)
            if not dedicated:
                child = schema_name(key) + "Client"
                if child == name or child in imports.children.values():
                    raise ClientNameError(
                        f"Python client class name collision at {child}"
                    )
                imports.children[key] = child
                lines.append(f"        self.{key} = {child}({arg})")
                continue
            child = _class(
                (*path, key),
                entry,
                classes,
                imports=imports,
                session=True,
            )
            imports.used.update(("sessions", "AsyncIterator", "asynccontextmanager"))
            lines.append("        self._ctx = ctx")
            for method in _session_methods(entry):
                imports.add(method)
            methods.extend(_connect_method(".".join(path), entry, session=child))
        elif entry.socket or entry.webrtc:
            imports.add(entry)
            methods.extend(_socket_method(key, entry))
        elif entry.binding:
            lines.append(f"        self.{key} = {entry.binding}")
        else:
            imports.add(entry)
            methods.extend(_http_method(key, entry))
    if dedicated_namespace:
        lines.extend(
            [
                "",
                "    async def aclose(self) -> None:",
                "        await self._websocket.aclose()",
                "",
                "    @property",
                "    def state(self) -> WebSocketConnectionState:",
                "        return self._websocket.state",
                "",
                "    @property",
                "    def closed(self) -> Future[BaseException | None]:",
                "        return self._websocket.closed",
            ]
        )
    lines.extend(methods)
    return name


def _connect_method(namespace: str, members: _Namespace, *, session: str) -> list[str]:
    names = {method.connection for method in _session_methods(members)}
    connections = "".join(
        python_string(name) + ", " for name in sorted(filter(None, names))
    )
    variables = _path_variables(members)
    parameters = [*_CONNECT_PARAMETERS, *map(python_identifier, variables)]
    if len(set(parameters)) < len(parameters):
        raise ClientNameError(
            f"URL variables of {namespace}.connect() collide with each other or with "
            f"its options: {', '.join(variables)}"
        )
    values = [f"{python_string(name)}: {python_identifier(name)}" for name in variables]
    return [
        "",
        "    @asynccontextmanager",
        "    async def connect(",
        "        self, *,",
        *(
            f"        {python_identifier(name)}: {annotation},"
            for name, annotation in variables.items()
        ),
        "        reconnect: bool = False,",
        "        on_state_change: WebSocketStateHandler | None = None,",
        f"    ) -> AsyncIterator[{session}]:",
        "        async with self._ctx.session(",
        f"            ({connections}), {mapping('', values)},",
        "            reconnect=reconnect, on_state_change=on_state_change,",
        "        ) as websocket:",
        f"            yield {session}(websocket)",
    ]


def _path_variables(members: _Namespace) -> dict[str, str]:
    variables: dict[str, str] = {}
    for method in _session_methods(members):
        variables.update(method.path_variables)
    return variables


def _session_methods(members: _Namespace) -> Iterator[PythonMethod]:
    for entry in members.values():
        if isinstance(entry, dict):
            yield from _session_methods(entry)
        else:
            yield entry


def _socket_method(name: str, method: PythonMethod) -> list[str]:
    parameters = ["self", *(["*", *method.signature] if method.signature else [])]
    target = "webrtc.open" if method.webrtc else "socket_url"
    return [
        "",
        f"    def {name}(",
        *(f"        {parameter}," for parameter in parameters),
        f"    ) -> {method.returns or 'str'}:",
        f"        return self._ctx.{target}(",
        f"            {python_string(method.webrtc or method.socket)},",
        *(f"            {argument}," for argument in method.arguments),
        "        )",
    ]


def _http_method(name: str, method: PythonMethod) -> list[str]:
    if method.verb == "stream":
        prefix, action = "def", "return"
    else:
        prefix = "async def"
        action = "await" if method.returns == "None" else "return await"
    return [
        "",
        f"    {prefix} {name}(",
        "        self,",
        "        *,",
        *(f"        {argument}," for argument in method.signature),
        f"    ) -> {method.returns}:",
        f"        {action} self._http.{method.verb}(",
        *(f"            {argument}," for argument in method.arguments),
        "        )",
    ]
