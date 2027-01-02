import ast
import builtins
import importlib.util
import sys
from collections import Counter
from collections.abc import (
    Callable,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Set,
)
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, product
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple, Self, cast

from fastapi_canon.errors import ConfigurationError

from .declarations import (
    CallableSignature,
    ClassHierarchy,
    GenericAlias,
    ProviderAlias,
    ProviderBinding,
    SymbolValue,
)
from .libraries import inherits, overlaps_source
from .memory import (
    Input,
    Memory,
    ProjectFact,
    Recall,
    RecordedNames,
    Result,
    Topic,
)
from .scan import ParsedModule, parse_module
from .syntax import (
    FunctionNode,
    assigned_names,
    attribute_stores,
    attribute_writes,
    bound_value,
    extended_names,
    global_names,
    has_parameters,
    has_two_arguments,
    is_docstring,
    is_dotted,
    is_generator,
    is_homogeneous,
    keyword_value,
    local_bindings,
    mounts_router,
    nested_statements,
    parameter_defaults,
    parsed_annotation,
    reference_positions,
    scope_nodes,
    skips_constructor,
    stored_name,
    stored_value,
    stores,
    subscript_items,
    union_members,
    unpacked_names,
    walk_executed,
)

type SymbolEnvironment = dict[str, SymbolValue]
type _FactoryEnvironment = dict[str, tuple[str | None, ...]]

_PROPERTIES = frozenset({"builtins.property", "functools.cached_property"})
_DYNAMIC = frozenset(
    f"builtins.{name}"
    for name in (
        "__import__",
        "compile",
        "delattr",
        "eval",
        "exec",
        "getattr",
        "setattr",
        "super",
    )
)
_HANDLER_DECLARATIONS = frozenset(
    {
        "method",
        "stream",
        "tool",
        "prompt",
        "resource",
        "socket",
        "webrtc",
    }
)
LIBRARY_VALUE = "builtins.object"
_BROAD_EXCEPTIONS = frozenset({"builtins.Exception", "builtins.BaseException"})
_OPAQUE_ANNOTATIONS = frozenset(
    {
        "builtins.object",
        "builtins.type",
        "typing.Any",
        "typing.Type",
        "typing.Callable",
        "typing.Awaitable",
        "typing.Coroutine",
        "collections.abc.Callable",
        "collections.abc.Awaitable",
        "collections.abc.Coroutine",
    }
)
_INJECTED = frozenset(
    {
        "dishka.FromDishka",
        "dishka.integrations.fastapi.FromDishka",
        "fastapi_canon.Inject",
        "fastapi_canon.routing.injection.Inject",
    }
)
_ANNOTATED = frozenset({"typing.Annotated", "typing_extensions.Annotated"})
_TRANSPARENT_ANNOTATIONS = frozenset(
    {
        *_ANNOTATED,
        "typing.ClassVar",
        "typing.Final",
        "typing.Required",
        "typing.NotRequired",
        "typing.ReadOnly",
        "typing_extensions.Required",
        "typing_extensions.NotRequired",
        "typing_extensions.ReadOnly",
        *_INJECTED,
        "sqlalchemy.orm.Mapped",
        "sqlalchemy.orm.base.Mapped",
    }
)
_UNIONS = frozenset({"typing.Union", "typing.Optional"})
_SELF_TYPES = frozenset({"typing.Self", "typing_extensions.Self"})
_ITERABLES = frozenset(
    {
        "builtins.list",
        "builtins.set",
        "builtins.frozenset",
        "collections.deque",
        *(
            f"collections.abc.{name}"
            for name in (
                "AsyncGenerator",
                "AsyncIterable",
                "AsyncIterator",
                "Collection",
                "Generator",
                "Iterable",
                "Iterator",
                "MutableSequence",
                "MutableSet",
                "Sequence",
                "Set",
            )
        ),
        *(
            f"typing.{name}"
            for name in (
                "AbstractSet",
                "AsyncGenerator",
                "AsyncIterable",
                "AsyncIterator",
                "Collection",
                "Deque",
                "FrozenSet",
                "Generator",
                "Iterable",
                "Iterator",
                "List",
                "MutableSequence",
                "MutableSet",
                "Sequence",
                "Set",
            )
        ),
    }
)
_MAPPINGS = frozenset(
    {
        "builtins.dict",
        "collections.OrderedDict",
        "collections.defaultdict",
        "collections.abc.Mapping",
        "collections.abc.MutableMapping",
        "typing.Dict",
        "typing.Mapping",
        "typing.MutableMapping",
    }
)
_TUPLES = frozenset({"builtins.tuple", "typing.Tuple"})
_CONTAINERS = _ITERABLES | _MAPPINGS | _TUPLES
_CLASS_TYPES = frozenset({"builtins.type", "typing.Type"})
_CONTEXT_VARIABLE = "contextvars.ContextVar"
_ITEM_READS = frozenset({"get", "pop", "popleft", "setdefault"})
_MODEL_FACTORIES = frozenset(
    {
        "model_construct",
        "model_copy",
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
    }
)
_GENERICS = frozenset({"typing.Generic", "typing_extensions.Generic"})
_CALLABLES = frozenset({"typing.Callable", "collections.abc.Callable"})
_TYPE_PARAMETERS = frozenset(
    f"{module}.{name}"
    for module, name in product(
        ("typing", "typing_extensions"), ("TypeVar", "ParamSpec", "TypeVarTuple")
    )
)
_AWAITABLES = frozenset(
    {
        "typing.Awaitable",
        "typing.Coroutine",
        "collections.abc.Awaitable",
        "collections.abc.Coroutine",
    }
)
_COPIES = frozenset(
    f"builtins.{name}" for name in ("list", "tuple", "set", "frozenset", "sorted")
)
ASYNC_CONTEXT_MANAGER = "contextlib.AbstractAsyncContextManager"
CONTEXT_MANAGERS = frozenset(
    {
        ASYNC_CONTEXT_MANAGER,
        "contextlib.AbstractContextManager",
        "typing.AsyncContextManager",
        "typing.ContextManager",
    }
)
_SCOPED_OPEN = frozenset(
    {
        "fastapi_canon.Scoped.open",
        "fastapi_canon.composition.Scoped.open",
        "fastapi_canon.composition.scopes.Scoped.open",
    }
)
_PROVIDERS = frozenset({"dishka.Provider", "dishka.provider.Provider"})
_PROVIDE = frozenset(
    {
        "dishka.provide",
        "dishka.provider.provide",
        "dishka.alias",
        "dishka.provider.alias",
    }
)
_ALIASES = frozenset({"dishka.alias", "dishka.provider.alias"})
_REGISTRATIONS = frozenset(
    {"provide", "provide_all", "alias", "decorate", "from_context"}
)
_NAMING_CALLS = frozenset(
    {"builtins.staticmethod", "typing.NewType", "typing_extensions.NewType"}
)
_CONSTRUCTOR_DECORATORS = frozenset(
    {
        "attr.attrs",
        "attr.dataclass",
        "attr.s",
        "dataclasses.dataclass",
        "pydantic.dataclasses.dataclass",
        *(
            f"{module}.{name}"
            for module, name in product(
                ("attr", "attrs"), ("define", "frozen", "mutable")
            )
        ),
    }
)
_CONSTRUCTOR_BASES = (
    "msgspec.Struct",
    "pydantic.BaseModel",
    "pydantic_settings.BaseSettings",
    "sqlmodel.SQLModel",
)
_PROTOCOLS = frozenset({"typing.Protocol", "typing_extensions.Protocol"})
_MARKER_BASES = _PROTOCOLS | {"abc.ABC", "typing.Generic", "typing_extensions.Generic"}
_ITERATORS = frozenset(
    f"{module}.{name}"
    for module, name in product(
        ("collections.abc", "typing"),
        ("Iterator", "AsyncIterator", "Generator", "AsyncGenerator"),
    )
)
_SOCKET_DECLARATIONS = frozenset(
    {
        "fastapi_canon.WebSocket",
        "fastapi_canon.websockets.websocket.WebSocket",
    }
)
_API_ROUTERS = frozenset(
    {
        "fastapi_canon.Router",
        "fastapi_canon.routing.api_router.Router",
    }
)
_APPLICATIONS = frozenset({"fastapi.FastAPI", "fastapi.applications.FastAPI"})
_COMPOSITIONS = frozenset(
    {
        "fastapi_canon.Application",
        "fastapi_canon.composition.application.Application",
    }
)
_WORKERS = frozenset(
    {
        "fastapi_canon.Worker",
        "fastapi_canon.composition.worker.Worker",
    }
)
_FEATURES = frozenset(
    {
        "fastapi_canon.Feature",
        "fastapi_canon.composition.feature.Feature",
    }
)
_INHERITED_OPTIONS = frozenset(
    {
        "requires",
        "raises",
        "http_statuses",
        "dependencies",
        "websocket",
    }
)
ERROR_PRESETS = {
    401: "Unauthenticated",
    403: "Forbidden",
    404: "NotFound",
    409: "Conflict",
    422: "InvalidArgument",
    429: "RateLimited",
    503: "Unavailable",
}
ERROR_CATEGORIES = frozenset(
    f"fastapi_canon.error.{name}" for name in ERROR_PRESETS.values()
)
ERROR_CONSTRUCTORS = frozenset(
    {"fastapi_canon.Error", "fastapi_canon.error.error.Error"}
)
ERROR_DECLARATIONS = ERROR_CATEGORIES | ERROR_CONSTRUCTORS
_FACTORY_DECLARATIONS = _API_ROUTERS | _SOCKET_DECLARATIONS | ERROR_DECLARATIONS

_REQUESTS = frozenset(
    {
        "fastapi.Request",
        "fastapi.requests.Request",
        "starlette.requests.Request",
    }
)
_WEBSOCKETS = frozenset(
    {
        "fastapi.WebSocket",
        "fastapi.websockets.WebSocket",
        "starlette.websockets.WebSocket",
    }
)
_CONNECTIONS = frozenset(
    {
        "starlette.requests.HTTPConnection",
        "fastapi.requests.HTTPConnection",
    }
)
_FRAMEWORK_EXCEPTIONS = {
    "starlette.exceptions.HTTPException": "builtins.Exception",
    "fastapi.exceptions.HTTPException": "starlette.exceptions.HTTPException",
    "starlette.exceptions.WebSocketException": "builtins.Exception",
}
_FRAMEWORK_ALIASES = {
    "fastapi.HTTPException": "fastapi.exceptions.HTTPException",
    "fastapi.WebSocketException": "starlette.exceptions.WebSocketException",
    "fastapi.exceptions.WebSocketException": "starlette.exceptions.WebSocketException",
}
_RESULT_TYPES = frozenset(
    f"{module}.{name}"
    for module, name in (
        *product(
            ("sqlalchemy.engine", "sqlalchemy.engine.result"),
            ("Result", "ScalarResult", "MappingResult"),
        ),
        *product(
            ("sqlalchemy.ext.asyncio", "sqlalchemy.ext.asyncio.result"),
            ("AsyncResult", "AsyncScalarResult", "AsyncMappingResult"),
        ),
    )
)
_EXTERNAL_RETURNS = {
    f"{owner}.{method}": (returned, True)
    for owner, (method, returned) in product(
        (
            "sqlalchemy.ext.asyncio.AsyncSession",
            "sqlalchemy.ext.asyncio.session.AsyncSession",
            "sqlalchemy.ext.asyncio.AsyncConnection",
            "sqlalchemy.ext.asyncio.engine.AsyncConnection",
        ),
        (
            ("execute", "sqlalchemy.engine.Result"),
            ("scalars", "sqlalchemy.engine.ScalarResult"),
            ("stream", "sqlalchemy.ext.asyncio.AsyncResult"),
            ("stream_scalars", "sqlalchemy.ext.asyncio.AsyncScalarResult"),
        ),
    )
}


def _walk_error(error: OSError) -> None:
    raise error


@dataclass(frozen=True, slots=True)
class SourceDefinition:
    name: str
    module: str
    node: FunctionNode | ast.ClassDef
    owner: str | None = None
    enclosing: ast.AST | None = None


class _MountSite(NamedTuple):
    module: str
    line: int
    form: str


@dataclass(frozen=True, slots=True)
class _RouterInclude:
    site: _MountSite
    parent_module: str
    parent: ast.expr
    extends_contract: bool
    unconditional: bool


class ValueSource(NamedTuple):
    site: SourceDefinition | None
    module: str
    value: ast.expr


class _ConstructionSite(NamedTuple):
    site: SourceDefinition | None
    module: str
    call: ast.Call


class _MountCall(NamedTuple):
    module: str
    call: ast.Call
    unconditional: bool | None
    owner: ast.AST | None


class Composition(NamedTuple):
    module: str
    call: ast.Call
    routers: frozenset[ast.expr]
    resolved: bool


class RouteOwner(NamedTuple):
    module: str
    subject: ast.expr
    transport: str


class CallRegistration(NamedTuple):
    module: str
    declaration: ast.Attribute | ast.Call
    handler: ast.expr | None
    enclosing: ast.AST | None


class _ScopeBody(NamedTuple):
    site: SourceDefinition | None
    module: str
    body: list[ast.stmt]


class _StoredParameter(NamedTuple):
    argument: str
    position: int | None
    default: ast.expr | None
    module: str

    @classmethod
    def assigned_in(
        cls,
        constructor: SourceDefinition,
        stores: Sequence[tuple[SourceDefinition, ast.stmt]],
        name: str,
    ) -> Self | None:
        assert isinstance(constructor.node, ast.FunctionDef)
        arguments = constructor.node.args
        receiver, *positional = [*arguments.posonlyargs, *arguments.args]
        if len(stores) != 1 or stores[0][0] != constructor:
            return None
        value = stored_value(stores[0][1], receiver.arg, name)
        parameters = {item.arg: item for item in [*positional, *arguments.kwonlyargs]}
        if not isinstance(value, ast.Name) or value.id not in parameters:
            return None
        defaults = parameter_defaults(arguments)
        index = (
            [item.arg for item in positional].index(value.id)
            if any(item.arg == value.id for item in positional)
            else None
        )
        return cls(value.id, index, defaults.get(value.id), constructor.module)


class _DeclaredField(NamedTuple):
    name: str
    statement: ast.AnnAssign
    module: str


@dataclass(frozen=True, slots=True)
class _Constructions:
    calls: dict[str, list[_ConstructionSite]]
    escaped: set[str]
    replaced: set[str] = field(default_factory=set)
    injected: set[str] = field(default_factory=set)

    def include(self, other: Self) -> None:
        for name, sites in other.calls.items():
            self.calls.setdefault(name, []).extend(sites)
        self.escaped.update(other.escaped)
        self.replaced.update(other.replaced)
        self.injected.update(other.injected)

    def about(self, name: str) -> object:
        return (
            self.calls.get(name),
            name in self.escaped,
            name in self.replaced,
            name in self.injected,
        )


class SourceIndex:
    def __init__(self) -> None:
        self._paths: dict[str, Path] = {}
        self._definitions: dict[str, SourceDefinition] = {}
        self._bindings: dict[str, tuple[str, ast.expr] | str] = {}
        self._uncertain: dict[str, list[tuple[str, int]]] = {}
        self._nested: list[SourceDefinition] = []
        self._touched: set[Input] = set()
        self._unresolved_mounts: list[_MountSite] = []
        self._unresolved_namespaces = False
        self._router_parents: dict[ast.expr, list[_RouterInclude]] = {}
        self._feature_routers: set[ast.expr] = set()
        self._partial_parents: set[ast.expr] = set()
        self._compositions: tuple[Composition, ...] | None = None
        self._error_declarations: list[tuple[str, ast.expr]] = []
        self._call_registrations: list[CallRegistration] = []
        self._helper_calls: dict[ast.AST, list[tuple[str, ast.Call]]] = {}
        self._roots: list[Path] = []
        self._references: set[str] = set()
        self._externals: dict[str, bool] = {}
        self._declared_externals: frozenset[str] = frozenset()
        self._members: dict[str, list[str]] | None = None
        self._keys: dict[ast.expr, str] = {}
        self._mros: dict[str, tuple[tuple[str, ...] | None, frozenset[Input]]] = {}
        self._hierarchy: ClassHierarchy | None = None
        self._implementers: dict[str, tuple[list[str], frozenset[Input]]] = {}
        self._trees: dict[str, ast.Module] = {}
        self._syntax: dict[str, ParsedModule] = {}
        self._mounts_indexed = False
        self._structure = False
        self._recall: Recall | None = None
        self._named: dict[str, tuple[ProjectFact, ...]] = {}
        self._provided_values: dict[str, list[ValueSource] | None] | None = None
        self._provider_aliases: dict[str, list[ProviderAlias]] = {}
        self._alias_parameters: dict[str, list[str]] = {}
        self._annotations: dict[str, ast.expr] = {}
        self._extended: dict[str, Set[str]] = {}
        self._globals: dict[str, Set[str]] = {}
        self._writes: dict[str, Counter[str]] = {}
        self._constructions: _Constructions | None = None
        self._ports: dict[str, list[ProviderBinding]] | None = None
        self._supplies: Counter[str | None] | None = None
        self._fields: dict[str, tuple[dict[str, SymbolValue], frozenset[Input]]] = {}
        self._building: set[str] = set()
        self._local_definitions: dict[int, SourceDefinition] | None = None
        self._packages: frozenset[str] | None = None

    @property
    def paths(self) -> Mapping[str, Path]:
        return MappingProxyType(self._paths)

    def statements(self, module: str) -> Sequence[ast.stmt]:
        return self._trees[module].body

    def syntax(self, module: str) -> ParsedModule:
        self._touched.add(module)
        return self._syntax[module]

    @property
    def definitions(self) -> Mapping[str, SourceDefinition]:
        return MappingProxyType(self._definitions)

    @property
    def nested(self) -> tuple[SourceDefinition, ...]:
        return tuple(self._nested)

    def _index_mounts(self) -> None:
        if not self._structure:
            return
        self._touched.update(self._syntax)
        if not self._mounts_indexed:
            for module, parsed in self._syntax.items():
                if not self.referenced(module) and parsed.contains(
                    "include", "routers", "router_factory"
                ):
                    for call, direct in parsed.facts.mounts:
                        self._index_mount(call, module, unconditional=direct)
            self._mounts_indexed = True

    def has_router_parent(self, router: ast.Call) -> bool:
        self._index_mounts()
        return router in self._router_parents

    def inherited_namespace(self, router: ast.Call) -> str | None:
        self._index_mounts()
        names: list[str] = []
        child: ast.expr = router
        while parents := self._router_parents.get(child):
            mount = parents[0]
            parent = mount.parent
            if (
                len(parents) > 1
                or child in self._feature_routers
                or not isinstance(parent, ast.Call)
            ):
                return None
            if not mount.unconditional:
                target = self.resolve(parent.func, mount.parent_module)
                return ".".join(reversed(names)) if target in _APPLICATIONS else None
            match keyword_value(parent, "namespace"):
                case None | ast.Constant(value=None):
                    pass
                case ast.Constant(value=str() as name):
                    names.append(name)
                case _:
                    return None
            if any(keyword.arg is None for keyword in parent.keywords):
                return None
            child = parent
        if child is router and self._unresolved_namespaces:
            return None
        return ".".join(reversed(names))

    def router_ancestors(
        self, router: ast.Call
    ) -> tuple[list[tuple[str, ast.Call]], list[_MountSite]]:
        self._index_mounts()
        layers: list[tuple[str, ast.Call]] = []
        unresolved = list(self._unresolved_mounts)
        pending: list[tuple[ast.expr, bool]] = [(router, True)]
        visited: set[tuple[ast.expr, bool]] = set()
        while pending:
            child, certain = pending.pop()
            if (child, certain) in visited:
                continue
            visited.add((child, certain))
            parents = self._router_parents.get(child, [])
            unique = (
                certain and len(parents) == 1 and child not in self._feature_routers
            )
            for mount in parents:
                known = unique and mount.unconditional
                pending.append((mount.parent, known))
                if mount.extends_contract:
                    if known and isinstance(mount.parent, ast.Call):
                        self._touched.add(mount.parent_module)
                        layers.append((mount.parent_module, mount.parent))
                    else:
                        unresolved.append(mount.site)
        layers.reverse()
        return layers, unresolved

    @property
    def compositions(self) -> tuple[Composition, ...]:
        if self._compositions is None:
            found: list[Composition] = []
            with self._untracked():
                for module, tree in self._trees.items():
                    if module not in self._references:
                        found.extend(self._composed_in(module, tree))
            self._compositions = tuple(found)
        return self._compositions

    def declares_worker(self) -> bool:
        with self._untracked():
            return any(
                self._constructs_worker(module)
                for module in self._syntax
                if module not in self._references
            )

    def _constructs_worker(self, module: str) -> bool:
        return any(
            isinstance(node, ast.Call)
            and is_dotted(node.func)
            and self.resolve(node.func, module) in _WORKERS
            for node, _ in self._syntax[module].calls_and_functions
        )

    def compositions_of(self, layers: Iterable[ast.Call]) -> tuple[Composition, ...]:
        lineage: set[ast.expr] = set()
        for layer in layers:
            lineage |= self._lineage(layer)
        if any(lineage & item.routers for item in self.compositions):
            return tuple(
                item
                for item in self.compositions
                if lineage & item.routers or not item.resolved
            )
        return self.compositions

    def _composed_in(self, module: str, tree: ast.Module) -> Iterator[Composition]:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and is_dotted(node.func)
                and self.resolve(node.func, module) in _COMPOSITIONS
            ):
                yield self._composition(node, module)

    def _composition(self, call: ast.Call, module: str) -> Composition:
        routers: set[ast.expr] = set()
        with self._untracked():
            features = self._listed(call, "features", module)
            resolved = None not in features
            for scope, feature in filter(None, features):
                if (
                    not isinstance(feature, ast.Call)
                    or self.resolve(feature.func, scope) not in _FEATURES
                ):
                    resolved = False
                    continue
                for item in self._listed(feature, "routers", scope):
                    if (
                        item is not None
                        and isinstance(item[1], ast.Call)
                        and self.resolve(item[1].func, item[0]) in _API_ROUTERS
                    ):
                        routers.add(item[1])
                    else:
                        resolved = False
            resolved = resolved and not any(map(self.uncertainties, self.touched))
        partial = any(
            routers & self._lineage(parent) for parent in self._partial_parents
        )
        return Composition(module, call, frozenset(routers), resolved and not partial)

    def _listed(
        self, call: ast.Call, option: str, module: str
    ) -> list[tuple[str, ast.expr] | None]:
        listed: list[tuple[str, ast.expr] | None] = [
            None for item in call.keywords if item.arg is None
        ]
        value = keyword_value(call, option)
        pending = [] if value is None else [(module, value)]
        visited: set[ast.expr] = set()
        while pending:
            scope, node = pending.pop()
            scope, node = self.value(node, scope)
            if node in visited:
                listed.append(None)
                continue
            visited.add(node)
            match node:
                case ast.List() | ast.Tuple():
                    for element in node.elts:
                        if isinstance(element, ast.Starred):
                            pending.append((scope, element.value))
                        else:
                            listed.append(self.value(element, scope))
                case ast.BinOp(op=ast.Add()):
                    pending.extend([(scope, node.left), (scope, node.right)])
                case _:
                    listed.append(None)
        return listed

    def _lineage(self, router: ast.expr) -> set[ast.expr]:
        lineage: set[ast.expr] = set()
        pending = [router]
        while pending:
            child = pending.pop()
            if child not in lineage:
                lineage.add(child)
                pending.extend(
                    mount.parent for mount in self._router_parents.get(child, ())
                )
        return lineage

    def socket_declaration(
        self, node: ast.expr, module: str
    ) -> tuple[str, ast.Call] | None:
        scope, value = self.value(node, module)
        if (
            isinstance(value, ast.Call)
            and self.resolve(value.func, scope) in _SOCKET_DECLARATIONS
        ):
            return scope, value
        return None

    def referenced(self, module: str) -> bool:
        return module in self._references

    @property
    def error_declarations(self) -> tuple[tuple[str, ast.expr], ...]:
        return tuple(self._error_declarations)

    @property
    def call_registrations(self) -> tuple[CallRegistration, ...]:
        return tuple(self._call_registrations)

    @property
    def touched(self) -> frozenset[str]:
        return frozenset(
            item
            for item in self._touched
            if isinstance(item, str) and item in self._paths
        )

    @property
    def inputs(self) -> frozenset[Input]:
        return frozenset(self._touched)

    @property
    def packages(self) -> frozenset[str]:
        if self._packages is None:
            self._packages = frozenset(
                module.partition(".")[0] for module in self._paths
            )
        return self._packages

    def fingerprint(self, item: Input) -> object:
        if isinstance(item, ProjectFact):
            with self._untracked():
                return self._fact(item)
        known = item in self._paths
        while item and item not in self._syntax:
            item = item.rpartition(".")[0]
        return known, self._syntax.get(item)

    def _fact(self, fact: ProjectFact) -> object:
        answers: dict[Topic, Callable[[str], object]] = {
            Topic.CONSTRUCTIONS: self._construction_sites,
            Topic.DEFINITION: self.definition,
            Topic.IMPLEMENTATIONS: self._bound_to,
            Topic.IMPLEMENTERS: self._implemented_by,
            Topic.MEMBERS: lambda name: self._member_owners().get(name),
            Topic.MODULE: self._paths.__contains__,
            Topic.PROVIDED: self._provided_by,
            Topic.REPLACED: self._construction_sites,
            Topic.SIGNATURE: self._signature,
            Topic.SOURCE: self.fingerprint,
            Topic.SUBCLASSES: self._subclassed,
        }
        return answers[fact.topic](fact.name)

    def _construction_sites(self, name: str) -> object:
        return self._construction_index().about(name)

    def _bound_to(self, name: str) -> object:
        return self._port_bindings().get(name), self._sole_binding(name)

    def _provided_by(self, name: str) -> object:
        provided = self._provided_index()
        return provided.get(name), self._provider_aliases.get(name)

    def _implemented_by(self, name: str) -> object:
        self.implementers(name)
        return self._implementers[name]

    def _subclassed(self, name: str) -> object:
        hierarchy = self._class_hierarchy()
        return hierarchy.subclasses.get(name), hierarchy.unresolved

    def _touched_names(self) -> frozenset[str]:
        return frozenset(item for item in self._touched if isinstance(item, str))

    def reset_usage(self, modules: set[str]) -> None:
        self._touched = set(modules)

    def implementers(self, port: str) -> list[str]:
        if port not in self._implementers:
            with self.track_usage():
                found = self._find_implementers(port)
                self._implementers[port] = found, self._touched_names()
        names, modules = self._implementers[port]
        self.record_usage(modules)
        self._touched.add(ProjectFact(Topic.IMPLEMENTERS, port))
        return list(names)

    def recall_from(self, memory: Memory) -> Recall:
        self._recall = recall = Recall(memory, self.fingerprint)
        self._definitions = RecordedNames(self._definitions, self._record_name)
        self._bindings = RecordedNames(self._bindings, self._record_name)
        self._alias_parameters = RecordedNames(
            self._alias_parameters, self._record_name
        )
        return recall

    def recalled(self, key: Hashable) -> Result | None:
        return self._recall.get(key) if self._recall is not None else None

    def remember(self, key: Hashable, result: Result) -> None:
        if self._recall is not None:
            self._recall.store(key, result)

    def use(self, definition: SourceDefinition) -> None:
        self._touched.add(ProjectFact(Topic.SOURCE, definition.module))

    def _record_name(self, name: str) -> None:
        if name not in self._named:
            self._named[name] = self._located(name)
        self._touched.update(self._named[name])

    def _located(self, name: str) -> tuple[ProjectFact, ...]:
        if name.partition(".")[0] not in self.packages:
            return ()
        module = name
        while module and module not in self._syntax:
            module = module.rpartition(".")[0]
        facts = [ProjectFact(Topic.SOURCE, module)] if module else []
        path = self._paths.get(module)
        if path is None or path.name == "__init__.py":
            facts.append(ProjectFact(Topic.DEFINITION, name))
        return tuple(facts)

    def reuse[T](self, key: Hashable, module: str, compute: Callable[[], T]) -> T:
        if self._recall is None:
            return compute()
        result = self._recall.get(key)
        if result is None:
            with self.track_usage():
                self._touched.add(module)
                result = Result(value=compute(), inputs=self.inputs)
            self._recall.store(key, result)
        self.record_usage(result.inputs)
        return cast("T", result.value)

    def record_usage(self, inputs: Set[Input]) -> None:
        self._touched.update(inputs)

    def local_definition(self, node: ast.AST) -> SourceDefinition | None:
        if self._local_definitions is None:
            self._local_definitions = {id(item.node): item for item in self._nested}
        return self._local_definitions.get(id(node))

    def imports(self, node: ast.Import | ast.ImportFrom, module: str) -> dict[str, str]:
        if isinstance(node, ast.Import):
            return {
                alias.asname or alias.name.split(".")[0]: self._canonical(
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
                for alias in node.names
            }
        path = self._paths.get(module)
        package = path is not None and path.name == "__init__.py"
        prefix = module.split(".") if package else module.split(".")[:-1]
        if node.level:
            prefix = prefix[: len(prefix) - node.level + 1]
            target = ".".join([*prefix, *([node.module] if node.module else [])])
        else:
            target = node.module or ""
        return {
            alias.asname or alias.name: self._canonical(f"{target}.{alias.name}")
            for alias in node.names
            if alias.name != "*"
        }

    def iter_definitions(self) -> Iterator[SourceDefinition]:
        return iter(self._definitions.values())

    def uncertainties(self, module: str) -> tuple[tuple[str, int], ...]:
        return tuple(self._uncertain.get(module, ()))

    @contextmanager
    def track_usage(self) -> Iterator[None]:
        previous = self._touched
        self._touched = set()
        try:
            yield
        finally:
            previous.update(self._touched)
            self._touched = previous

    @contextmanager
    def _untracked(self) -> Iterator[None]:
        previous = self._touched
        self._touched = set()
        try:
            yield
        finally:
            self._touched = previous

    @classmethod
    def read(
        cls,
        roots: list[Path],
        references: Sequence[Path] = (),
        *,
        external: Sequence[str] = (),
    ) -> Self:
        source = cls._read(roots, references, structure=False)
        scanned = sorted(source.packages.intersection(external))
        if scanned:
            raise ConfigurationError(
                f"external packages are in the source roots: {', '.join(scanned)}"
            )
        source._declared_externals = frozenset(external)
        return source

    @classmethod
    def for_structure(
        cls, roots: Sequence[Path], references: Sequence[Path] = ()
    ) -> Self:
        return cls._read(roots, references, structure=True)

    @classmethod
    def _read(  # noqa: C901, PLR0912 -- visits every definition kind
        cls, roots: Sequence[Path], references: Sequence[Path], *, structure: bool
    ) -> Self:
        source = cls()
        source._structure = structure
        calls: list[_MountCall] = []
        for root, reference in [
            *((item, False) for item in roots),
            *((item, True) for item in references),
        ]:
            root = root.resolve()
            if not root.is_dir():
                raise ConfigurationError(f"source root is not a directory: {root}")
            source._roots.append(root)
            for directory, directories, files in root.walk(on_error=_walk_error):
                if directory != root and "pyvenv.cfg" in files:
                    directories.clear()
                    continue
                directories[:] = sorted(
                    name
                    for name in directories
                    if not name.startswith(".")
                    and name not in {"__pycache__", "node_modules"}
                )
                parents = directory.relative_to(root).parts
                siblings = {*directories, *files}
                for filename in sorted(files):
                    if not filename.endswith(".py"):
                        continue
                    path = directory / filename
                    name = filename.removesuffix(".py")
                    package = name == "__init__"
                    module = ".".join(parents if package else (*parents, name))
                    if (
                        structure
                        and name in siblings
                        and (directory / name / "__init__.py").is_file()
                    ):
                        continue
                    if module in source._paths:
                        if source._paths[module] == path and reference == (
                            module in source._references
                        ):
                            continue
                        raise ConfigurationError(f"duplicate module {module!r}: {path}")
                    source._paths[module] = path
                    if reference:
                        source._references.add(module)
                    parsed = parse_module(path)
                    source._trees[module] = parsed.tree
                    names: set[str] = set()
                    source._index(
                        module, parsed.tree.body, package=package, names=names
                    )
                    source._syntax[module] = parsed
                    if not structure:
                        calls.extend(source._contract_calls(module, names))
        for module, call, direct, _ in calls:
            source._index_mount(call, module, unconditional=direct)
        if structure:
            return source
        source._index_helper_calls()
        source._index_route_factories()
        return source

    def _contract_calls(self, module: str, names: set[str]) -> Iterator[_MountCall]:
        tree = self._trees[module]
        reference = module in self._references
        indexed = {id(self._definitions[name].node) for name in names}
        unconditional = {
            stmt.value
            for stmt in tree.body
            if isinstance(stmt, ast.Expr | ast.Assign | ast.AnnAssign)
        }
        applied: set[ast.AST] = set()
        for node, owner in self._syntax[module].calls_and_functions:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                applied.update(node.decorator_list)
            match node:
                case ast.Call() if not reference:
                    if node not in applied:
                        applied.add(node.func)
                        self._index_registration(node, module, owner)
                    self._error_declarations.extend(
                        (module, item.value)
                        for item in node.keywords
                        if item.arg in {"raises", "errors"}
                    )
                    if mounts_router(node):
                        direct = node in unconditional if owner is None else None
                        yield _MountCall(module, node, direct, owner)
                case ast.FunctionDef() | ast.AsyncFunctionDef() if (
                    id(node) not in indexed
                ):
                    self._nested.append(
                        SourceDefinition(
                            f"{module}.<local>.{node.name}:{node.lineno}",
                            module,
                            node,
                            enclosing=owner,
                        )
                    )

    def _index_mount(  # noqa: C901, PLR0912 -- visits every definition kind
        self, call: ast.Call, module: str, *, unconditional: bool | None
    ) -> None:
        target = self.resolve(call.func, module)
        if isinstance(call.func, ast.Attribute) and call.func.attr == "include_router":
            site = _MountSite(module, call.lineno, "include_router")
            scope, parent = self.value(call.func.value, module)
            children: Sequence[ast.expr | None] = [
                call.args[0] if call.args else keyword_value(call, "router")
            ]
            children_module = module
        elif target in _API_ROUTERS:
            include = keyword_value(call, "include")
            if include is None:
                return
            scope, parent = module, call
            site = _MountSite(module, call.lineno, "include=")
            children_module, sequence = self.value(include, module)
            children = (
                sequence.elts if isinstance(sequence, ast.List | ast.Tuple) else [None]
            )
        else:
            if target in _COMPOSITIONS:
                factory = keyword_value(call, "router_factory")
                if factory is not None and self._extends_included_routes(
                    factory, module, set()
                ):
                    self._unresolved_mounts.append(
                        _MountSite(module, call.lineno, "router_factory=")
                    )
            elif target in _FEATURES:
                routers = keyword_value(call, "routers")
                if routers is not None:
                    scope, sequence = self.value(routers, module)
                    if isinstance(sequence, ast.Tuple | ast.List):
                        self._feature_routers.update(
                            self.value(item, scope)[1] for item in sequence.elts
                        )
            return

        extends = self._extends_included_routes(parent, scope, set())
        named = isinstance(parent, ast.Call) and any(
            keyword.arg in {None, "namespace"} for keyword in parent.keywords
        )
        unresolved = False
        for child in children:
            if child is None or unconditional is None:
                unresolved = True
                continue
            child_scope, declaration = self.value(child, children_module)
            if (
                not isinstance(declaration, ast.Call)
                or self.resolve(declaration.func, child_scope) not in _API_ROUTERS
            ):
                unresolved = True
                continue
            known = (
                unconditional
                and isinstance(parent, ast.Call)
                and self.resolve(parent.func, scope) in _API_ROUTERS
            )
            self._router_parents.setdefault(declaration, []).append(
                _RouterInclude(site, scope, parent, extends, known)
            )
        if unresolved:
            self._partial_parents.add(parent)
        if extends and unresolved:
            self._unresolved_mounts.append(site)
        if named and unresolved:
            self._unresolved_namespaces = True

    def _index_registration(
        self, call: ast.Call, module: str, owner: ast.AST | None
    ) -> None:
        target = call.func
        handler = call.args[0] if call.args else None
        declaration: ast.Attribute | ast.Call
        if isinstance(target, ast.Call):
            declaration = target
        elif isinstance(target, ast.Attribute) and target.attr == "add_api_route":
            declaration = call
            handler = (
                call.args[1] if len(call.args) > 1 else keyword_value(call, "endpoint")
            )
        elif not isinstance(target, ast.Attribute) or (
            target.attr not in _HANDLER_DECLARATIONS
        ):
            return
        else:
            declaration, handler = call, None
        self._call_registrations.append(
            CallRegistration(module, declaration, handler, owner)
        )

    def _index_helper_calls(self) -> None:
        helpers = {
            item.enclosing for item in self._call_registrations if item.enclosing
        }
        if not helpers:
            return
        for module, tree in self._trees.items():
            if module in self._references:
                continue
            for statement in tree.body:
                if not isinstance(statement, ast.Expr | ast.Assign | ast.AnnAssign):
                    continue
                call = statement.value
                if not isinstance(call, ast.Call) or not is_dotted(call.func):
                    continue
                helper = self._definitions.get(self.resolve(call.func, module) or "")
                if helper is not None and helper.node in helpers:
                    self._helper_calls.setdefault(helper.node, []).append(
                        (
                            module,
                            call,
                        )
                    )

    def helper_arguments(
        self, enclosing: ast.AST | None, receiver: ast.expr
    ) -> Iterator[tuple[str, ast.expr]]:
        if not isinstance(
            enclosing, ast.FunctionDef | ast.AsyncFunctionDef
        ) or not isinstance(receiver, ast.Name):
            return
        arguments = enclosing.args
        positional = [*arguments.posonlyargs, *arguments.args]
        named = {arg.arg for arg in (*arguments.args, *arguments.kwonlyargs)}
        for module, call in self._helper_calls.get(enclosing, ()):
            if (
                receiver.id in named
                and (value := keyword_value(call, receiver.id)) is not None
            ):
                yield module, value
            for parameter, argument in zip(positional, call.args, strict=False):
                if isinstance(argument, ast.Starred):
                    break
                if parameter.arg == receiver.id:
                    yield module, argument

    def _extends_included_routes(
        self, node: ast.expr, module: str, seen: set[int]
    ) -> bool:
        module, node = self.value(node, module)
        if id(node) in seen:
            return False
        seen.add(id(node))
        keywords: list[ast.keyword] = []
        match node:
            case ast.Lambda():
                return self._extends_included_routes(node.body, module, seen)
            case ast.Call():
                name = self.resolve(node.func, module)
                keywords = node.keywords
            case ast.Name() | ast.Attribute():
                name = self.resolve(node, module)
            case _:
                return False
        if name in _API_ROUTERS:
            return any(
                item.arg is None
                or (
                    item.arg in _INHERITED_OPTIONS
                    and not (
                        isinstance(item.value, ast.Constant)
                        and item.value.value is None
                    )
                )
                for item in keywords
            )
        definition = self._definitions.get(name) if name is not None else None
        if definition is None or not isinstance(
            definition.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            return False
        return any(
            isinstance(statement, ast.Return)
            and statement.value is not None
            and self._extends_included_routes(statement.value, definition.module, seen)
            for statement in ast.walk(definition.node)
        )

    def _index_route_factories(self) -> None:  # noqa: C901, PLR0912 -- visits every definition kind
        for factory in list(self._definitions.values()):
            node = factory.node
            if factory.owner or factory.module in self._references:
                continue
            if not isinstance(node, ast.FunctionDef):
                continue
            if node.decorator_list or has_parameters(node.args):
                continue
            if (
                not node.body
                or not isinstance(node.body[-1], ast.Return)
                or not any(
                    isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                    for item in node.body
                )
            ):
                continue
            names: list[str] = []
            values: list[ast.expr] = []
            supported = True
            for statement in node.body[:-1]:
                if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
                    names.append(statement.name)
                elif isinstance(statement, ast.Assign) and all(
                    isinstance(target, ast.Name) for target in statement.targets
                ):
                    names.extend(
                        target.id
                        for target in statement.targets
                        if isinstance(target, ast.Name)
                    )
                    values.append(statement.value)
                elif (
                    isinstance(statement, ast.AnnAssign)
                    and isinstance(statement.target, ast.Name)
                    and statement.value
                ):
                    names.append(statement.target.id)
                    values.append(statement.value)
                elif not isinstance(statement, ast.Pass) and not is_docstring(
                    statement
                ):
                    supported = False
            returned = node.body[-1].value
            returns = (
                returned.elts
                if isinstance(returned, ast.Tuple | ast.List)
                else [returned]
            )
            if not supported or len(names) != len(set(names)):
                continue
            if not returns or not all(isinstance(item, ast.Name) for item in returns):
                continue
            scope = f"{factory.name}.<locals>"
            self._paths[scope] = self._paths[factory.module]
            for name in self._bindings.keys() | self._definitions.keys():
                parent, _, local = name.rpartition(".")
                if parent == factory.module and local not in names:
                    self._bindings[f"{scope}.{local}"] = name
            indexed: set[str] = set()
            self._index(scope, node.body[:-1], package=False, names=indexed)
            valid_values = all(
                self._route_factory_value(value, scope) for value in values
            )
            for item in returns:
                assert item is not None
                module, value = self.value(item, scope)
                if (
                    not isinstance(value, ast.Call)
                    or self.resolve(value.func, module) not in _API_ROUTERS
                ):
                    valid_values = False
            if not valid_values:
                self._paths.pop(scope)
                self._bindings = {
                    name: value
                    for name, value in self._bindings.items()
                    if not name.startswith(f"{scope}.")
                }
                self._definitions = {
                    name: definition
                    for name, definition in self._definitions.items()
                    if not name.startswith(f"{scope}.")
                }
                self._uncertain.pop(scope, None)
                continue
            self._uncertain.setdefault(scope, []).extend(
                self._uncertain.get(factory.module, [])
            )
            indexed_nodes = {id(self._definitions[name].node) for name in indexed}
            self._nested = [
                definition
                for definition in self._nested
                if id(definition.node) not in indexed_nodes
            ]

    def _route_factory_value(  # noqa: PLR0911 -- one branch per syntax form
        self, node: ast.expr, module: str, seen: frozenset[int] = frozenset()
    ) -> bool:
        if id(node) in seen:
            return False
        seen = seen | {id(node)}
        match node:
            case ast.Constant():
                return True
            case ast.Name() | ast.Attribute():
                resolved = self.resolve(node, module)
                if resolved in _FACTORY_DECLARATIONS or resolved in self._definitions:
                    return True
                scope, value = self.value(node, module)
                return (
                    value is not node or scope != module
                ) and self._route_factory_value(value, scope, seen)
            case ast.Call():
                constructor = self.resolve(node.func, module)
                arguments = [*node.args, *(item.value for item in node.keywords)]
                return constructor in _FACTORY_DECLARATIONS and all(
                    self._route_factory_value(value, module, seen)
                    for value in arguments
                )
            case ast.List() | ast.Tuple() | ast.Set():
                return all(
                    self._route_factory_value(value, module, seen)
                    for value in node.elts
                )
            case ast.Dict():
                entries = [*(key for key in node.keys if key), *node.values]
                return all(
                    self._route_factory_value(value, module, seen) for value in entries
                )
            case ast.Starred():
                return self._route_factory_value(node.value, module, seen)
            case ast.BinOp(op=ast.Add()):
                return self._route_factory_value(
                    node.left, module, seen
                ) and self._route_factory_value(node.right, module, seen)
        return False

    def _index(  # noqa: C901, PLR0912 -- visits every definition kind
        self, module: str, body: list[ast.stmt], *, package: bool, names: set[str]
    ) -> None:
        for node in body:
            match node:
                case ast.Import():
                    for alias in node.names:
                        local = alias.asname or alias.name.split(".")[0]
                        self._bindings[f"{module}.{local}"] = (
                            alias.name if alias.asname else local
                        )
                case ast.ImportFrom():
                    prefix = module.split(".") if package else module.split(".")[:-1]
                    if node.level:
                        prefix = prefix[: len(prefix) - node.level + 1]
                        target = ".".join(
                            [
                                *prefix,
                                *([node.module] if node.module else []),
                            ]
                        )
                    else:
                        target = node.module or ""
                    for alias in node.names:
                        self._bindings[f"{module}.{alias.asname or alias.name}"] = (
                            f"{target}.{alias.name}"
                        )
                case ast.Assign():
                    for target_node in node.targets:
                        if isinstance(target_node, ast.Name):
                            if f"{module}.{target_node.id}" in self._bindings:
                                self._uncertain.setdefault(module, []).append(
                                    (
                                        f"reassigned module binding: {target_node.id}",
                                        node.lineno,
                                    )
                                )
                            self._bindings[f"{module}.{target_node.id}"] = (
                                module,
                                node.value,
                            )
                        else:
                            self._uncertain.setdefault(module, []).append(
                                ("unsupported module assignment", node.lineno)
                            )
                case ast.AnnAssign() if isinstance(node.target, ast.Name):
                    if node.value is not None:
                        if f"{module}.{node.target.id}" in self._bindings:
                            self._uncertain.setdefault(module, []).append(
                                (
                                    f"reassigned module binding: {node.target.id}",
                                    node.lineno,
                                )
                            )
                        self._bindings[f"{module}.{node.target.id}"] = (
                            module,
                            node.value,
                        )
                        self._annotations[f"{module}.{node.target.id}"] = (
                            node.annotation
                        )
                case ast.TypeAlias() if isinstance(node.name, ast.Name):
                    alias_name = f"{module}.{node.name.id}"
                    self._bindings[alias_name] = module, node.value
                    self._alias_parameters[alias_name] = [
                        parameter.name
                        for parameter in node.type_params
                        if isinstance(
                            parameter, ast.TypeVar | ast.ParamSpec | ast.TypeVarTuple
                        )
                    ]
                case (
                    ast.AugAssign()
                    | ast.Delete()
                    | ast.For()
                    | ast.While()
                    | ast.Try()
                    | ast.With()
                    | ast.Match()
                ):
                    self._uncertain.setdefault(module, []).append(
                        ("dynamic module declarations", node.lineno)
                    )
                case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                    name = f"{module}.{node.name}"
                    self._definitions[name] = SourceDefinition(name, module, node)
                    names.add(name)
                    if isinstance(node, ast.ClassDef):
                        for member in node.body:
                            if isinstance(
                                member, ast.FunctionDef | ast.AsyncFunctionDef
                            ):
                                key = f"{name}.{member.name}"
                                self._definitions[key] = SourceDefinition(
                                    key, module, member, name
                                )
                                names.add(key)
                case ast.If():
                    self._index(module, node.body, package=package, names=names)
                    self._index(module, node.orelse, package=package, names=names)
                    if ast.unparse(node.test) not in {
                        "TYPE_CHECKING",
                        "typing.TYPE_CHECKING",
                    }:
                        self._uncertain.setdefault(module, []).append(
                            ("conditional module declarations", node.lineno)
                        )
                case ast.Expr() if (
                    isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr in {"append", "extend", "insert", "update"}
                ):
                    self._uncertain.setdefault(module, []).append(
                        (
                            "dynamic module declarations or contract mutation",
                            node.lineno,
                        )
                    )

    def _canonical(self, name: str, seen: frozenset[str] = frozenset()) -> str:
        self._touched.add(name.rpartition(".")[0])
        if name in seen:
            return name
        binding = self._bindings.get(name)
        if isinstance(binding, str):
            return self._canonical(binding, seen | {name})
        if binding is not None and isinstance(binding[1], ast.Name | ast.Attribute):
            return self.resolve(binding[1], binding[0], seen=seen | {name}) or name
        prefix, separator, member = name.rpartition(".")
        followable = prefix in self._bindings and prefix not in self._paths
        if separator and followable and prefix not in seen:
            resolved = self._canonical(prefix, seen | {name})
            if resolved != prefix:
                return self._canonical(f"{resolved}.{member}", seen | {name})
        return _FRAMEWORK_ALIASES.get(name, name)

    def receiver(self, node: ast.expr, module: str, scope: ast.AST | None) -> str:
        env: SymbolEnvironment = {}
        if scope is not None:
            annotations = {
                item.arg: item.annotation
                for item in ast.walk(scope)
                if isinstance(item, ast.arg)
            }
            bindings = local_bindings(scope)
            env.update(dict.fromkeys(bindings, SymbolValue()))
            for name in bindings:
                annotation = annotations.get(name)
                value = bound_value(ast.Name(id=name), bindings)
                if annotation is not None:
                    env[name] = self.typed(annotation, module)
                elif value is not None:
                    env[name] = self.infer(value, module, env)
        return self.infer(node, module, env).name

    def exception(self, name: str) -> bool:
        order = self.mro(name) or ()
        return "builtins.Exception" in order or (
            name in self._definitions and any(self._opaque(item) for item in order)
        )

    def library_callable(
        self, node: ast.expr, module: str, env: SymbolEnvironment
    ) -> bool:
        value = self.infer(node, module, env)
        stated = value.instance or isinstance(node, ast.Call)
        if stated and value.name and self.library(value.name):
            return True
        origin = self.origin(node, module, env)
        if self.key(node) not in env:
            _, node = self.value(node, module)
        if origin is None:
            return False
        returned_by_builtin = (
            isinstance(node, ast.Call | ast.Subscript)
            and origin.startswith("builtins.")
            and not origin.startswith(f"{LIBRARY_VALUE}.")
        )
        return not returned_by_builtin

    def origin(  # noqa: C901, PLR0911, PLR0912 -- one branch per syntax form
        self,
        node: ast.expr,
        module: str,
        env: SymbolEnvironment | None = None,
        *,
        seen: frozenset[str] = frozenset(),
    ) -> str | None:
        name = self.resolve(node, module, env)
        if name is not None:
            if name in _DYNAMIC or name in self._definitions or name in seen:
                return None
            if self.external(name):
                return name
            binding = self._bindings.get(name)
            if isinstance(binding, tuple):
                return self.origin(binding[1], binding[0], seen=seen | {name})
            field = self._class_field(name)
            if field is not None:
                return (
                    field.name if field.instance and self.library(field.name) else None
                )
        match node:
            case ast.Constant() if node.value is not None:
                return f"builtins.{type(node.value).__name__}"
            case ast.JoinedStr():
                return "builtins.str"
            case ast.List() | ast.Tuple() | ast.Set() | ast.Dict():
                return f"builtins.{type(node).__name__.lower()}"
            case ast.ListComp() | ast.SetComp() | ast.DictComp():
                return f"builtins.{type(node).__name__[:-4].lower()}"
            case ast.Await():
                return self.origin(node.value, module, env, seen=seen)
            case ast.Call():
                called = self.origin(node.func, module, env, seen=seen)
                owner, _, method = (called or "").rpartition(".")
                if owner in _CONTAINERS and method in _ITEM_READS:
                    return self._library_item(node, module, env, seen=seen)
                return called
            case ast.Subscript():
                container = self.origin(node.value, module, env, seen=seen)
                if container in _CONTAINERS and not isinstance(node.slice, ast.Slice):
                    return self._library_item(node, module, env, seen=seen)
                return container
            case ast.Attribute():
                receiver = self.origin(node.value, module, env, seen=seen)
                if receiver is None or (
                    isinstance(node.value, ast.Call | ast.Await | ast.Subscript)
                    and node.attr in self.members
                ):
                    return None
                return f"{receiver}.{node.attr}"
        return None

    def _library_item(
        self,
        node: ast.expr,
        module: str,
        env: SymbolEnvironment | None,
        *,
        seen: frozenset[str],
    ) -> str | None:
        item = self.infer(node, module, env or {}, seen=seen)
        return item.name if item.instance and self.library(item.name) else None

    def _class_field(self, name: str) -> SymbolValue | None:
        owner, _, attribute = name.rpartition(".")
        if owner not in self._definitions:
            return None
        return self.fields(owner).get(attribute)

    def library(self, name: str) -> bool:
        return name not in self._definitions and self.external(name)

    def library_subclass(self, name: str, bases: Sequence[str]) -> bool:
        packages = {base.partition(".")[0] for base in bases}
        names = [
            item
            for item in self.mro(name) or ()
            if item.partition(".")[0] in packages and self.library(item)
        ]
        return bool(names) and inherits(names, bases)

    def unlocated(self, name: str) -> bool:
        return name.partition(".")[0] not in self.packages and not self.external(name)

    def framework_exception(self, name: str) -> bool:
        return name in _FRAMEWORK_EXCEPTIONS

    def websocket_exception(self, name: str) -> bool:
        return "starlette.exceptions.WebSocketException" in (self.mro(name) or [])

    def _opaque(self, name: str) -> bool:
        known = name in _MARKER_BASES or name in _FRAMEWORK_EXCEPTIONS
        return not (known or name in self._definitions or name.startswith("builtins."))

    def condition(
        self, node: ast.expr, module: str, env: SymbolEnvironment
    ) -> bool | None:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            result = self.condition(node.operand, module, env)
            return not result if result is not None else None
        if (
            isinstance(node, ast.Call)
            and self.resolve(node.func, module, env) == "builtins.isinstance"
            and has_two_arguments(node)
        ):
            value = self.infer(node.args[0], module, env)
            target = self.resolve(node.args[1], module, env)
            if value.instance and value.name in _REQUESTS | _WEBSOCKETS:
                if target in _WEBSOCKETS:
                    return value.name in _WEBSOCKETS
                if target in _REQUESTS:
                    return value.name in _REQUESTS
        return None

    def _mro(self, name: str, seen: frozenset[str]) -> list[str] | None:  # noqa: C901, PLR0911 -- one branch per syntax form
        if name in _FRAMEWORK_EXCEPTIONS:
            framework_base = _FRAMEWORK_EXCEPTIONS[name]
            order = self.mro(framework_base, seen | {name})
            return [name, *order] if order else None
        if name.startswith("builtins.") and name.count(".") == 1:
            value = getattr(builtins, name.split(".")[1], None)
            if isinstance(value, type):
                return [f"builtins.{base.__name__}" for base in value.__mro__]
        if name in _MARKER_BASES:
            return [name, "builtins.object"]
        definition = self._definitions.get(name)
        if definition is None or not isinstance(definition.node, ast.ClassDef):
            return [name, "builtins.object"] if self.library(name) else None
        bases = [
            self.resolve(
                base.value if isinstance(base, ast.Subscript) else base,
                definition.module,
            )
            for base in definition.node.bases
        ]
        if not bases:
            bases = ["builtins.object"]
        sequences: list[list[str]] = []
        for base in bases:
            order = self.mro(base, seen | {name}) if base else None
            if order is None:
                return None
            sequences.append(list(order))
        direct_bases = [base for base in bases if base is not None]
        sequences.append(direct_bases)
        result = [name]
        while remaining := [sequence for sequence in sequences if sequence]:
            candidate = next(
                (
                    seq[0]
                    for seq in remaining
                    if all(seq[0] not in other[1:] for other in remaining)
                ),
                None,
            )
            if candidate is None:
                return None
            result.append(candidate)
            for sequence in remaining:
                if sequence[0] == candidate:
                    sequence.pop(0)
        return result

    def exception_union(self, function: SourceDefinition) -> list[str | None]:
        node = function.node
        if isinstance(node, ast.ClassDef) or node.returns is None:
            return [None]
        module, result = self.value(node.returns, function.module)
        if isinstance(result, ast.Constant) and isinstance(result.value, str):
            try:
                result = ast.parse(result.value, mode="eval").body
            except SyntaxError:
                return [None]
        if (
            isinstance(result, ast.Subscript)
            and self.resolve(result.value, module) == "typing.Union"
        ):
            members = subscript_items(result)
        else:
            members = union_members(result)
        if len(members) < 2:
            return [None]
        names = [self.annotation(member, module) for member in members]
        return [
            name
            if name and name not in _BROAD_EXCEPTIONS and self.exception(name)
            else None
            for name in names
        ]

    def returned_exceptions(
        self, function: SourceDefinition, env: SymbolEnvironment
    ) -> list[str | None]:
        node = function.node
        if isinstance(node, ast.ClassDef) or any(
            isinstance(item, ast.NamedExpr | ast.Yield | ast.YieldFrom)
            for item in walk_executed(node.body)
        ):
            return [None]
        if any(
            self.resolve(decorator, function.module)
            not in {"builtins.staticmethod", "builtins.classmethod"}
            for decorator in node.decorator_list
        ):
            return [None]

        def exception_type(
            expression: ast.expr, assigned: _FactoryEnvironment
        ) -> tuple[str | None, ...]:
            local = {**env, **dict.fromkeys(assigned, SymbolValue())}
            value = self.infer(expression, function.module, local)
            if not value.instance or self.broad_exception(
                value, expression, function.module, env=local
            ):
                return (None,)
            if value.name == "builtins.BaseException" or self.exception(value.name):
                return (value.name,)
            return (None,)

        result, remaining = self._factory_block(node.body, exception_type, {})
        if remaining is not None:
            result.append(None)
        return result

    def environment(
        self,
        function: SourceDefinition,
        receiver: str | None = None,
        dependency_transport: str | None = None,
        *,
        type_arguments: tuple[str, ...] = (),
        exact: bool = False,
    ) -> SymbolEnvironment:
        assert isinstance(function.node, ast.FunctionDef | ast.AsyncFunctionDef)
        env: SymbolEnvironment = {}
        bindings = self._type_bindings(function, type_arguments, receiver)
        arguments = function.node.args
        for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
            env[arg.arg] = SymbolValue()
            if arg.annotation is not None:
                value = self.typed(arg.annotation, function.module, bindings)
                if value.name in _CONNECTIONS and dependency_transport in {
                    "http",
                    "sse",
                    "mcp",
                }:
                    value = SymbolValue("starlette.requests.Request", instance=True)
                if value.name or value.returns:
                    env[arg.arg] = value
        if function.owner:
            owner_type = receiver if receiver is not None else function.owner
            positional = [*arguments.posonlyargs, *arguments.args]
            if positional:
                if self.classmethod(function) or function.node.name == "__new__":
                    env[positional[0].arg] = SymbolValue(
                        owner_type, arguments=type_arguments, exact=exact
                    )
                elif not any(
                    self.resolve(decorator, function.module) == "builtins.staticmethod"
                    for decorator in function.node.decorator_list
                ):
                    receiver_name = positional[0].arg
                    env[receiver_name] = SymbolValue(
                        owner_type,
                        instance=True,
                        arguments=type_arguments,
                        exact=exact,
                    )
                    for attribute, value in self.fields(owner_type).items():
                        env[f"{receiver_name}.{attribute}"] = value
        return env

    def fields(self, owner: str) -> Mapping[str, SymbolValue]:  # noqa: C901, PLR0912 -- visits every field source
        if owner in self._fields:
            cached, modules = self._fields[owner]
            self._touched.update(modules)
            return cached
        definition = self._definitions.get(owner)
        if owner in self._building or definition is None:
            return {}
        if not isinstance(definition.node, ast.ClassDef):
            return {}
        self._building.add(owner)
        previous = self._touched
        self._touched = set()
        result: dict[str, SymbolValue] = {}
        try:
            lineage = self.lineage(owner)
            for name in reversed(lineage[0] if lineage else [owner]):
                definition = self._definitions[name]
                if not isinstance(definition.node, ast.ClassDef):
                    continue
                bindings = self._inherited_bindings(name, owner)
                for statement in definition.node.body:
                    self._field(
                        statement,
                        definition.module,
                        {},
                        receiver=None,
                        result=result,
                        bindings=bindings,
                    )
                constructor = self._definitions.get(f"{name}.__init__")
                if constructor is None or not isinstance(
                    constructor.node, ast.FunctionDef
                ):
                    continue
                parameters = [
                    *constructor.node.args.posonlyargs,
                    *constructor.node.args.args,
                    *constructor.node.args.kwonlyargs,
                ]
                if not parameters:
                    continue
                receiver = parameters[0].arg
                constructor_env: SymbolEnvironment = {
                    receiver: SymbolValue(owner, instance=True)
                }
                for arg in parameters[1:]:
                    if arg.annotation:
                        value = self.typed(arg.annotation, constructor.module, bindings)
                        if value.name or value.returns:
                            constructor_env[arg.arg] = value
                assigned: dict[str, SymbolValue] = {}
                conflicting: set[str] = set()
                for statement in nested_statements(constructor.node.body):
                    single: dict[str, SymbolValue] = {}
                    self._field(
                        statement,
                        constructor.module,
                        constructor_env,
                        receiver=receiver,
                        result=single,
                        bindings=bindings,
                    )
                    for attribute, value in single.items():
                        known = assigned.get(attribute, value)
                        if known.widened() != value.widened():
                            conflicting.add(attribute)
                        assigned[attribute] = (
                            value if known == value else value.widened()
                        )
                for attribute in conflicting:
                    assigned[attribute] = result.get(attribute, SymbolValue())
                result.update(assigned)
            replaceable = [
                attribute
                for attribute, value in result.items()
                if value.exact and self.subclasses(value.name)
            ]
            writes = self._attribute_writes(owner) if replaceable else Counter()
            for attribute in replaceable:
                if writes[attribute] > 1:
                    result[attribute] = result[attribute].widened()
        finally:
            self._building.discard(owner)
            modules = frozenset(self._touched)
            previous.update(self._touched)
            self._touched = previous
        self._fields[owner] = result, modules
        return result

    def attribute(self, owner: str, name: str) -> bool:
        lineage = self.lineage(owner)
        classes = [*(lineage[0] if lineage else [owner]), *self.subclasses(owner)]
        return any(
            name in self._callable_attributes(self._definitions[item])
            for item in dict.fromkeys(classes)
            if isinstance(self._definitions[item].node, ast.ClassDef)
        )

    def _attribute_writes(self, owner: str) -> Counter[str]:
        family: dict[str, None] = {}
        for item in (owner, *self.subclasses(owner)):
            lineage = self.lineage(item)
            family.update(dict.fromkeys(lineage[0] if lineage else [item]))
        writes: Counter[str] = Counter()
        for name in family:
            definition = self._definitions[name]
            assert isinstance(definition.node, ast.ClassDef)
            self._touched.add(definition.module)
            if name not in self._writes:
                self._writes[name] = attribute_writes(definition.node)
            writes.update(self._writes[name])
        return writes

    def attribute_sources(self, owner: str, name: str) -> list[ValueSource] | None:
        lineage = self.lineage(owner)
        if lineage is None or lineage[1]:
            return None
        classes = lineage[0]
        constructor = next(
            (
                self._definitions[f"{item}.__init__"]
                for item in classes
                if f"{item}.__init__" in self._definitions
            ),
            None,
        )
        parameter = self._stored_parameter(classes, constructor, name)
        if parameter is None or (
            constructor is None and any(map(self._replaced, (name, "**")))
        ):
            return None
        argument, position, default, module = parameter
        return self._argument_sources(
            owner,
            constructor,
            argument=argument,
            position=position,
            default=(default, module),
        )

    def _replaced(self, name: str) -> bool:
        self._touched.add(ProjectFact(Topic.REPLACED, name))
        return name in self._construction_index().replaced

    def parameter_sources(
        self, constructor: SourceDefinition, name: str
    ) -> list[ValueSource] | None:
        node = constructor.node
        if (
            constructor.owner is None
            or not isinstance(node, ast.FunctionDef)
            or node.name != "__init__"
        ):
            return None
        lineage = self.lineage(constructor.owner)
        if lineage is None or lineage[1]:
            return None
        arguments = node.args
        positional = [
            item.arg for item in [*arguments.posonlyargs, *arguments.args][1:]
        ]
        defaults = parameter_defaults(arguments)
        if name not in positional and name not in {
            item.arg for item in arguments.kwonlyargs
        }:
            return None
        return self._argument_sources(
            constructor.owner,
            constructor,
            argument=name,
            position=positional.index(name) if name in positional else None,
            default=(defaults.get(name), constructor.module),
        )

    def signatures(self, definition: SourceDefinition) -> list[SourceDefinition]:
        lineage = self.lineage(definition.name)
        owners = lineage[0] if lineage else [definition.name]
        generated = [owner for owner in owners if self._generates_constructor(owner)]
        for owner in owners:
            constructor = self._definitions.get(f"{owner}.__init__")
            if constructor is not None:
                return [constructor]
            if owner in generated:
                break
        result: list[SourceDefinition] = []
        overridden: set[str] = set()
        for owner in generated:
            declared = self._definitions[owner]
            assert isinstance(declared.node, ast.ClassDef)
            own = [
                item
                for item in self._declared_fields(declared.node, declared.module)
                if item.name not in overridden
            ]
            overridden.update(item.name for item in own)
            fields = [
                item for item in own if not skips_constructor(item.statement.value)
            ]
            parameters = [
                ast.arg(arg=item.name, annotation=item.statement.annotation)
                for item in fields
            ]
            defaults = [item.statement.value for item in fields]
            signature = ast.FunctionDef(
                name="__init__",
                args=ast.arguments(
                    posonlyargs=[],
                    args=[],
                    kwonlyargs=parameters,
                    kw_defaults=defaults,
                    defaults=[],
                ),
                body=[],
                decorator_list=[],
                type_params=[],
            )
            signature.lineno = declared.node.lineno
            result.append(
                SourceDefinition(f"{owner}.__init__", declared.module, signature, owner)
            )
        return result

    def lineage(self, name: str) -> tuple[list[str], bool] | None:
        order = self.mro(name)
        if order is None:
            return None
        return [item for item in order if item in self._definitions], any(
            self._opaque(item) for item in order
        )

    def abstract(self, function: SourceDefinition) -> bool:
        node = function.node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return False
        if any(
            self.resolve(decorator, function.module) == "abc.abstractmethod"
            for decorator in node.decorator_list
        ):
            return True
        owner = self._definitions.get(function.owner or "")
        return owner is not None and self._protocol(owner)

    def _injected_port(self, annotation: ast.expr | None, module: str) -> str | None:
        if annotation is None:
            return None
        module, node = self.value(annotation, module)
        if (
            not isinstance(node, ast.Subscript)
            or self.resolve(node.value, module) not in _INJECTED
            or self._type_arguments(node, module)
        ):
            return None
        definition = self._definitions.get(self.annotation(node, module) or "")
        if definition is None or self._protocol(definition):
            return None
        return definition.name

    def _find_implementers(self, port: str) -> list[str]:
        result = self.subclasses(port)
        definition = self._definitions.get(port)
        if definition is None or not isinstance(definition.node, ast.ClassDef):
            return result
        if not self._protocol(definition):
            return result
        required = [
            self._definitions[f"{port}.{member.name}"]
            for member in definition.node.body
            if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        if not required:
            return result
        known = {port, *result}
        for name in self._class_hierarchy().classes:
            if name in known:
                continue
            candidate = self._definitions[name]
            with self.track_usage():
                if all(
                    self._implements_member(candidate, member) for member in required
                ):
                    result.append(name)
                else:
                    self._touched.clear()
        return result

    def _protocol(self, definition: SourceDefinition) -> bool:
        return isinstance(definition.node, ast.ClassDef) and any(
            self.resolve(
                base.value if isinstance(base, ast.Subscript) else base,
                definition.module,
            )
            in _PROTOCOLS
            for base in definition.node.bases
        )

    def implementations(self, port: str) -> tuple[str | None, ...]:
        return self._bound(self._port_bindings(), port, frozenset())

    def _bound_class(self, port: str) -> str | None:
        binding = self._sole_binding(port)
        if binding is not None and binding.aliased:
            source = binding.implementation
            binding = self._sole_binding(source or "")
            if binding is None or binding.implementation != source:
                return None
        if binding is None or binding.aliased or binding.implementation is None:
            return None
        name = binding.implementation
        known = name in self._definitions and self.method(name, "__new__") is None
        return name if known else None

    def _sole_binding(self, port: str) -> ProviderBinding | None:
        self._touched.add(ProjectFact(Topic.IMPLEMENTATIONS, port))
        bindings = self._port_bindings().get(port, [])
        if len(bindings) != 1:
            return None
        if self._supplies is None:
            with self._untracked():
                self._supplies = Counter(self._registered_ports())
        known = self._supplies[port] == 1 and not self._supplies[None]
        return bindings[0] if known else None

    def _port_bindings(self) -> dict[str, list[ProviderBinding]]:
        if self._ports is None:
            self._ports = {}
            with self._untracked():
                for definition in list(self._definitions.values()):
                    if (
                        isinstance(definition.node, ast.ClassDef)
                        and definition.module not in self._references
                        and self._provider(definition.name)
                    ):
                        self._bind(definition.module, definition.node)
        return self._ports

    def injected_classes(self, function: SourceDefinition) -> SymbolEnvironment:
        assert isinstance(function.node, ast.FunctionDef | ast.AsyncFunctionDef)
        arguments = function.node.args
        result: SymbolEnvironment = {}
        for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
            port = self._injected_port(arg.annotation, function.module)
            name = self._bound_class(port) if port else None
            if name is not None and not any(
                self.key(item) == arg.arg for item, _ in stores(function.node)
            ):
                result[arg.arg] = SymbolValue(name, instance=True, exact=True)
        return result

    def _registered_ports(self) -> Iterator[str | None]:
        for module, parsed in self._syntax.items():
            if module in self._references or not parsed.contains(*_REGISTRATIONS):
                continue
            read: set[ast.AST] = set()
            for node, owner in parsed.calls_and_functions:
                if isinstance(node, ast.Call):
                    if node not in read and self._registers(node.func, module, node):
                        read.add(node.func)
                        yield from self._called_ports(node, module, owner)
                    continue
                for decorator in node.decorator_list:
                    call = decorator if isinstance(decorator, ast.Call) else None
                    marker = call.func if call else decorator
                    if self._registers(marker, module, call):
                        read.update((decorator, marker))
                        provides = keyword_value(call, "provides") if call else None
                        ports = self._ports_in([provides or node.returns], module)
                        known = len(node.decorator_list) == 1 and not (
                            call and keyword_value(call, "recursive")
                        )
                        certain = known and not self._rebinds(node.body, module)
                        yield from ports if certain else [*ports, *ports]
            if parsed.contains("dishka", "Provider", "provider") and any(
                load not in read and self._registers(load, module)
                for load in parsed.facts.loads
            ):
                yield None

    def _registers(
        self, node: ast.expr, module: str, call: ast.Call | None = None
    ) -> bool:
        if isinstance(node, ast.Attribute):
            if call and keyword_value(call, "provides"):
                return node.attr in _REGISTRATIONS
            return node.attr in _REGISTRATIONS - {"alias"} and (
                self._syntax[module].contains("dishka", "Provider", "provider")
            )
        name = self.resolve(node, module) or ""
        return name.startswith("dishka.") and (
            name.rpartition(".")[2] in _REGISTRATIONS
        )

    def _called_ports(
        self, call: ast.Call, module: str, owner: ast.AST | None
    ) -> list[str | None]:
        provides = keyword_value(call, "provides")
        sources = [*call.args, keyword_value(call, "source")]
        ports = [item for item in ([provides] if provides else sources) if item]
        hidden: set[str] = set()
        if isinstance(owner, ast.FunctionDef | ast.AsyncFunctionDef):
            hidden.update(
                item.arg for item in ast.walk(owner) if isinstance(item, ast.arg)
            )
            hidden.update(self.key(item) for item, _ in stores(owner))
        if not ports or any(item.arg in {None, "recursive"} for item in call.keywords):
            return [None]
        supplied = self._ports_in(ports, module, hidden)
        named = [item for item in sources if item]
        return supplied * 2 if self._rebinds(named, module) else supplied

    def _rebinds(self, nodes: Sequence[ast.AST], module: str) -> bool:
        return any(
            isinstance(item, ast.Name | ast.Attribute) and self._rebound(item, module)
            for item in chain.from_iterable(map(ast.walk, nodes))
        )

    def _ports_in(  # noqa: C901, PLR0912 -- one branch per syntax form
        self,
        nodes: Sequence[ast.expr | None],
        module: str,
        hidden: Set[str] = frozenset(),
    ) -> list[str | None]:
        pending = [(module, node) for node in nodes]
        seen: set[ast.expr] = set()
        ports: list[str | None] = []
        parents = False
        while pending:
            scope, node = pending.pop()
            if node is None or (isinstance(node, ast.Name) and node.id in hidden):
                return [None]
            if isinstance(node, ast.Name | ast.Attribute) and (
                self._rebound(node, scope)
            ):
                return [None]
            scope, node = self.value(node, scope)
            if node in seen:
                continue
            seen.add(node)
            nested: list[ast.expr] = []
            match node:
                case ast.Constant(value=str()):
                    parsed = parsed_annotation(node)
                    nested = [parsed] if parsed else []
                case ast.Constant():
                    continue
                case ast.Subscript(value=value):
                    items = subscript_items(node)
                    annotated = self.resolve(value, scope) in _ANNOTATED
                    nested = items[:1] if annotated else [value, *items]
                case ast.Tuple(elts=nested) | ast.List(elts=nested):
                    pass
                case ast.BinOp(op=ast.BitOr()):
                    nested = union_members(node)
                case ast.Call(func=func, args=nested) if (
                    self.resolve(func, scope) in _NAMING_CALLS
                ):
                    pass
                case ast.Name() | ast.Attribute():
                    name = self.resolve(node, scope) or ""
                    definition = self._definitions.get(name)
                    if definition is None:
                        package = name.partition(".")[0]
                        if package in {"", *self.packages} or name in _SELF_TYPES:
                            return [None]
                        parents = parents or name == "dishka.WithParents"
                    elif isinstance(definition.node, ast.ClassDef):
                        ports.append(name)
                    else:
                        pending.append((definition.module, definition.node.returns))
                case _:
                    return [None]
            pending.extend((scope, item) for item in nested)
        for port in tuple(ports) if parents else ():
            ports.extend(self.mro(port or "") or [None])
        return ports

    def _rebound(self, node: ast.Name | ast.Attribute, module: str) -> bool:
        if isinstance(node, ast.Attribute):
            module = self.resolve(node.value, module) or ""
        name = f"{module}.{node.attr if isinstance(node, ast.Attribute) else node.id}"
        seen: set[str] = set()
        while name not in seen:
            seen.add(name)
            scope, _, local = name.rpartition(".")
            parsed = self._syntax.get(scope)
            if parsed is not None and local in parsed.rebound:
                return True
            match self._bindings.get(name):
                case str() as target:
                    name = target
                case (scope, ast.Name(id=target)):
                    name = f"{scope}.{target}"
                case (scope, ast.Attribute() as target):
                    return self._rebound(target, scope)
        return False

    def injected_argument(
        self, constructor: SourceDefinition | None, argument: str
    ) -> list[ValueSource] | None:
        if constructor is None or not isinstance(
            constructor.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            return None
        parameter = next(
            (
                item
                for item in [
                    *constructor.node.args.posonlyargs,
                    *constructor.node.args.args,
                    *constructor.node.args.kwonlyargs,
                ]
                if item.arg == argument
            ),
            None,
        )
        if parameter is None or parameter.annotation is None:
            return None
        port = self._port_key(parameter.annotation, constructor.module)
        return self.provided(port) if port else None

    def _provided_index(self) -> dict[str, list[ValueSource] | None]:
        if self._provided_values is None:
            self._provided_values = {}
            with self._untracked():
                for definition in list(self._definitions.values()):
                    if (
                        isinstance(definition.node, ast.ClassDef)
                        and definition.module not in self._references
                        and self._provider(definition.name)
                    ):
                        self._index_provided(definition)
        return self._provided_values

    def provided(
        self, port: str, seen: frozenset[str] = frozenset()
    ) -> list[ValueSource] | None:
        index = self._provided_index()
        self._touched.add(ProjectFact(Topic.PROVIDED, port))
        aliases = self._provider_aliases.get(port, [])
        values = index.get(port, [] if aliases else None)
        if values is None:
            return None
        values = list(values)
        seen = seen | {port}
        for source, module, library in aliases:
            self._touched.update((module, ProjectFact(Topic.PROVIDED, source)))
            followed: list[ValueSource] | None = None
            if source in index or source in self._provider_aliases:
                followed = None if source in seen else self.provided(source, seen)
            elif library is not None:
                followed = [ValueSource(None, module, library)]
            if followed is None:
                return None
            values.extend(followed)
        self._touched.update(module for _, module, _ in values)
        return values

    def provider_factories(self) -> tuple[SourceDefinition, ...]:
        found = [
            definition
            for definition in self._definitions.values()
            if self.provider_method(definition)
        ]
        for module, tree in self._trees.items():
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not self._provides(node, module):
                    continue
                source = node.args[0] if node.args else keyword_value(node, "source")
                name = self.resolve(source, module) if source is not None else None
                definition = self._definitions.get(name or "")
                if definition is not None:
                    found.append(definition)
        return tuple(dict.fromkeys(found))

    def provider_method(self, definition: SourceDefinition) -> bool:
        if definition.owner is None or not self._provider(definition.owner):
            return False
        return isinstance(
            definition.node, ast.FunctionDef | ast.AsyncFunctionDef
        ) and any(
            self.resolve(
                item.func if isinstance(item, ast.Call) else item,
                definition.module,
            )
            in _PROVIDE
            for item in definition.node.decorator_list
        )

    def _provides(self, call: ast.Call, module: str) -> bool:
        if isinstance(call.func, ast.Attribute) and call.func.attr == "provide":
            return True
        return self.resolve(call.func, module) in _PROVIDE - _ALIASES

    def _index_provided(self, provider: SourceDefinition) -> None:
        assert isinstance(provider.node, ast.ClassDef)
        for member in provider.node.body:
            definition = self._definitions.get(
                f"{provider.name}.{getattr(member, 'name', '')}"
            )
            if isinstance(member, ast.Assign | ast.AnnAssign) and isinstance(
                member.value, ast.Call
            ):
                self._index_provider_call(member.value, provider.module)
            elif definition is not None and self.provider_method(definition):
                assert isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
                self._index_provider_method(member, definition)

    def _index_provider_call(self, call: ast.Call, module: str) -> None:
        kind = self.resolve(call.func, module)
        if kind not in _PROVIDE:
            return
        provides = keyword_value(call, "provides")
        port = self._port_key(provides, module) if provides else None
        alias = self._provider_alias(call, module)
        if port and alias and kind in _ALIASES:
            self._provider_aliases.setdefault(port, []).append(alias)
            return
        values = None
        if alias is not None and alias.library is not None:
            values = [ValueSource(None, module, alias.library)]
        self._add_provided(port, values)

    def _index_provider_method(
        self, node: FunctionNode, definition: SourceDefinition
    ) -> None:
        module = definition.module
        decorator = next(
            (
                item
                for item in node.decorator_list
                if isinstance(item, ast.Call)
                and self.resolve(item.func, module) in _PROVIDE
            ),
            None,
        )
        provides = keyword_value(decorator, "provides") if decorator else None
        provides = provides or self._provided(node.returns, module)
        port = self._port_key(provides, module) if provides else None
        values = [
            ValueSource(definition, module, item.value)
            for item in walk_executed(node.body)
            if isinstance(item, ast.Return | ast.Yield) and item.value is not None
        ]
        self._add_provided(port, values)

    def _add_provided(self, port: str | None, values: list[ValueSource] | None) -> None:
        assert self._provided_values is not None
        if port is None:
            return
        known = self._provided_values.get(port, [])
        self._provided_values[port] = (
            None if values is None or known is None else [*known, *values]
        )

    def _provider_alias(self, call: ast.Call, module: str) -> ProviderAlias | None:
        source = call.args[0] if call.args else keyword_value(call, "source")
        name = self._port_key(source, module) if source is not None else None
        if source is None or name is None:
            return None
        library = self._library_source(source, module)
        return ProviderAlias(name, module, source if library is not None else None)

    def _bind(self, module: str, provider: ast.ClassDef) -> None:
        assert self._ports is not None
        for member in provider.body:
            provides: ast.expr | None = None
            implementations: list[str | None] = []
            aliased: set[str | None] = set()
            match member:
                case (
                    ast.Assign(value=ast.Call() as call)
                    | ast.AnnAssign(value=ast.Call() as call)
                ):
                    if self.resolve(call.func, module) not in _PROVIDE:
                        continue
                    source = (
                        call.args[0] if call.args else keyword_value(call, "source")
                    )
                    provides = keyword_value(call, "provides") or source
                    if source is not None:
                        implementations.append(
                            self._class(source, module)
                            or self._library_source(source, module)
                        )
                    if self.resolve(call.func, module) in _ALIASES:
                        aliased.update(implementations)
                case ast.FunctionDef() | ast.AsyncFunctionDef():
                    decorator = next(
                        (
                            item
                            for item in member.decorator_list
                            if self.resolve(
                                item.func if isinstance(item, ast.Call) else item,
                                module,
                            )
                            in _PROVIDE
                        ),
                        None,
                    )
                    if decorator is None:
                        continue
                    if isinstance(decorator, ast.Call):
                        provides = keyword_value(decorator, "provides")
                    provides = provides or self._provided(member.returns, module)
                    implementations.extend(self._constructed(member, module))
                    aliased.update(self._parameter_classes(member, module).values())
            port = self.annotation(provides, module) if provides else None
            if port:
                self._ports.setdefault(port, []).extend(
                    ProviderBinding(implementation, module, implementation in aliased)
                    for implementation in implementations
                )

    def _library_source(self, node: ast.expr, module: str) -> str | None:
        module, node = self.value(node, module)
        name = self._port_key(node, module)
        if name is None or name in _OPAQUE_ANNOTATIONS | _DYNAMIC:
            return None
        return name if self.library(name) else None

    def _port_key(self, node: ast.expr, module: str) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        while isinstance(node, ast.Subscript) and (
            self.resolve(node.value, module) in _TRANSPARENT_ANNOTATIONS
        ):
            node = (
                node.slice.elts[0] if isinstance(node.slice, ast.Tuple) else node.slice
            )
        if isinstance(node, ast.Subscript):
            node = node.value
        return self.resolve(node, module)

    def _implements_member(
        self, candidate: SourceDefinition, member: SourceDefinition
    ) -> bool:
        assert isinstance(candidate.node, ast.ClassDef)
        name = member.node.name
        method = self.method(candidate.name, name)
        if method is not None:
            return not self.abstract(method) and self.getter(method) == self.getter(
                member
            )
        return (
            self.getter(member)
            and any(
                field.name == name
                for field in self._declared_fields(candidate.node, candidate.module)
            )
            and self._generates_constructor(candidate.name)
        )

    def _generates_constructor(self, owner: str) -> bool:
        definition = self._definitions[owner]
        assert isinstance(definition.node, ast.ClassDef)
        for decorator in definition.node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if self.resolve(target, definition.module) in _CONSTRUCTOR_DECORATORS:
                return not skips_constructor(decorator)
        return "typing.NamedTuple" in (self.mro(owner) or ()) or (
            self.library_subclass(owner, _CONSTRUCTOR_BASES)
        )

    def subclasses(self, owner: str) -> list[str]:
        hierarchy = self._class_hierarchy()
        self._touched.add(ProjectFact(Topic.SUBCLASSES, owner))
        names = hierarchy.subclasses.get(owner, [])
        for name in (*names, *hierarchy.unresolved):
            self.mro(name)
        return list(names)

    def _class_hierarchy(self) -> ClassHierarchy:
        if self._hierarchy is None:
            with self._untracked():
                orders = {
                    name: self.mro(name)
                    for name, definition in self._definitions.items()
                    if isinstance(definition.node, ast.ClassDef)
                }
                self._hierarchy = ClassHierarchy.of(orders)
        return self._hierarchy

    def http_connection(
        self, definition: SourceDefinition, node: ast.Call, argument: ast.expr
    ) -> bool:
        parameter = self.parameters(definition, node).get(id(argument))
        return (
            parameter is not None
            and parameter.annotation is not None
            and self.annotation(parameter.annotation, definition.module) in _CONNECTIONS
        )

    def parameters(
        self, definition: SourceDefinition, node: ast.Call
    ) -> dict[int, ast.arg]:
        callee = definition.node
        if not isinstance(callee, ast.FunctionDef | ast.AsyncFunctionDef):
            return {}
        positional = [*callee.args.posonlyargs, *callee.args.args]
        if definition.owner and positional and isinstance(node.func, ast.Attribute):
            positional = positional[1:]
        parameters = {
            id(value): parameter
            for parameter, value in zip(positional, node.args, strict=False)
        }
        named = {item.arg: item for item in [*positional, *callee.args.kwonlyargs]}
        for keyword in node.keywords:
            if keyword.arg in named:
                parameters[id(keyword.value)] = named[keyword.arg]
        return parameters

    def literal_getattr(
        self, node: ast.Call, module: str, env: SymbolEnvironment
    ) -> ast.Attribute | None:
        if (
            self.resolve(node.func, module, env) != "builtins.getattr"
            or node.keywords
            or len(node.args) not in {2, 3}
        ):
            return None
        owner, name = node.args[:2]
        if not (
            isinstance(name, ast.Constant)
            and isinstance(name.value, str)
            and name.value.isidentifier()
        ):
            return None
        return ast.copy_location(
            ast.Attribute(value=owner, attr=name.value, ctx=ast.Load()), node
        )

    def unpack(
        self,
        target: ast.Tuple | ast.List,
        value: ast.expr,
        module: str,
        *,
        env: SymbolEnvironment,
    ) -> list[SymbolValue] | None:
        if any(isinstance(item, ast.Starred) for item in target.elts):
            return None
        if isinstance(value, ast.Tuple | ast.List):
            if len(value.elts) != len(target.elts) or any(
                isinstance(item, ast.Starred) for item in value.elts
            ):
                return None
            return [self.infer(item, module, env) for item in value.elts]
        inferred = self.infer(value, module, env)
        if (
            inferred.name in _TUPLES
            and len(inferred.arguments) == len(target.elts)
            and "..." not in inferred.arguments
        ):
            return [_instance_value(item) for item in inferred.arguments]
        if inferred.element and inferred.name in _ITERABLES | _TUPLES:
            return [SymbolValue(inferred.element, instance=True)] * len(target.elts)
        return None

    def _argument_sources(  # noqa: C901 -- one branch per syntax form
        self,
        owner: str,
        constructor: SourceDefinition | None,
        *,
        argument: str,
        position: int | None,
        default: tuple[ast.expr | None, str],
    ) -> list[ValueSource] | None:
        constructed = [owner]
        for subclass in self.subclasses(owner):
            sub_lineage = self.lineage(subclass)
            sub_constructor = next(
                (
                    self._definitions[f"{item}.__init__"]
                    for item in (sub_lineage[0] if sub_lineage else [])
                    if f"{item}.__init__" in self._definitions
                ),
                None,
            )
            if sub_constructor != constructor or constructor is None:
                return None
            constructed.append(subclass)
        sources: list[ValueSource] = []
        for item in constructed:
            calls = self._constructions_of(item)
            if calls is None:
                return None
            if item in self._construction_index().injected:
                provided = self.injected_argument(constructor, argument)
                if provided is None:
                    return None
                sources.extend(provided)
            for site, site_module, call in calls:
                if any(isinstance(value, ast.Starred) for value in call.args) or any(
                    keyword.arg is None for keyword in call.keywords
                ):
                    return None
                positional = (
                    call.args[position]
                    if position is not None and position < len(call.args)
                    else None
                )
                value = next(
                    (
                        keyword.value
                        for keyword in call.keywords
                        if keyword.arg == argument
                    ),
                    positional,
                )
                if value is not None:
                    sources.append(ValueSource(site, site_module, value))
                elif default[0] is not None:
                    sources.append(ValueSource(None, default[1], default[0]))
        return sources

    def _constructions_of(self, owner: str) -> list[_ConstructionSite] | None:
        self._touched.add(ProjectFact(Topic.CONSTRUCTIONS, owner))
        index = self._construction_index()
        if owner in index.escaped:
            return None
        return index.calls.get(owner, [])

    def _construction_index(self) -> _Constructions:
        if self._constructions is None:
            with self._untracked():
                self._constructions = self._index_constructions()
        return self._constructions

    def _index_constructions(self) -> _Constructions:
        index = _Constructions({}, set())
        for module, parsed in self._syntax.items():
            scope = _ScopeBody(None, module, parsed.tree.body)
            index.include(
                self.reuse(
                    ("constructions", module),
                    module,
                    partial(self._constructed_in, [scope]),
                )
            )
        for definitions in (self._definitions.values(), self._nested):
            functions: dict[str, list[SourceDefinition]] = {}
            for item in definitions:
                if isinstance(item.node, ast.FunctionDef | ast.AsyncFunctionDef):
                    functions.setdefault(item.module, []).append(item)
            for module, items in functions.items():
                names = tuple(item.name for item in items)
                scopes = [_ScopeBody(item, module, item.node.body) for item in items]
                index.include(
                    self.reuse(
                        ("constructions", module, names),
                        module,
                        partial(self._constructed_in, scopes),
                    )
                )
        return index

    def _constructed_in(self, scopes: Sequence[_ScopeBody]) -> _Constructions:  # noqa: C901 -- visits every definition kind
        index = _Constructions({}, set())
        for site, module, body in scopes:
            nodes: list[ast.AST] = []
            for statement in body:
                nodes.extend(scope_nodes(statement))
            receiver = self._own_class(site)
            allowed: set[int] = set()
            for node in nodes:
                allowed.update(id(item) for item in reference_positions(node))
                injected = self._injected_class(node, module)
                if injected is not None:
                    index.injected.add(injected[0])
                    allowed.update(id(item) for item in injected[1])
            for node in nodes:
                match node:
                    case ast.Call():
                        if receiver is not None and _constructs_receiver(node, site):
                            index.escaped.update([receiver, *self.subclasses(receiver)])
                        name = self.resolve(node.func, module)
                        if name in {"dataclasses.replace", "copy.replace"}:
                            index.replaced.update(
                                keyword.arg or "**" for keyword in node.keywords
                            )
                        definition = self._definitions.get(name or "")
                        if definition is not None and isinstance(
                            definition.node, ast.ClassDef
                        ):
                            index.calls.setdefault(definition.name, []).append(
                                _ConstructionSite(site, module, node)
                            )
                    case ast.Name(ctx=ast.Load()) | ast.Attribute(ctx=ast.Load()) if (
                        id(node) not in allowed
                    ):
                        name = self.resolve(node, module)
                        definition = self._definitions.get(name or "")
                        if definition is not None and isinstance(
                            definition.node, ast.ClassDef
                        ):
                            index.escaped.add(definition.name)
        return index

    def _injected_class(
        self, node: ast.AST, module: str
    ) -> tuple[str, list[ast.expr]] | None:
        if not isinstance(node, ast.Call) or (
            self.resolve(node.func, module) not in _PROVIDE - _ALIASES
        ):
            return None
        source = keyword_value(node, "source") or (node.args[0] if node.args else None)
        if source is None or not isinstance(source, ast.Name | ast.Attribute):
            return None
        definition = self._definitions.get(self.resolve(source, module) or "")
        if definition is None or not isinstance(definition.node, ast.ClassDef):
            return None
        provides = keyword_value(node, "provides")
        return definition.name, [source, *([provides] if provides else [])]

    def _own_class(self, site: SourceDefinition | None) -> str | None:
        if site is None or site.owner is None:
            return None
        owner = self._definitions.get(site.owner)
        return (
            site.owner
            if owner is not None and isinstance(owner.node, ast.ClassDef)
            else None
        )

    def _stored_parameter(
        self,
        classes: list[str],
        constructor: SourceDefinition | None,
        name: str,
    ) -> _StoredParameter | None:
        stores: list[tuple[SourceDefinition, ast.stmt]] = []
        for item in classes:
            definition = self._definitions[item]
            assert isinstance(definition.node, ast.ClassDef)
            for member in definition.node.body:
                method = self._definitions.get(f"{item}.{getattr(member, 'name', '')}")
                if method is None or not isinstance(
                    member, ast.FunctionDef | ast.AsyncFunctionDef
                ):
                    continue
                stores.extend(
                    (method, store) for store in attribute_stores(member, name)
                )
        if constructor is not None:
            return _StoredParameter.assigned_in(constructor, stores, name)
        if stores:
            return None
        fields: list[_DeclaredField] = []
        dataclass = False
        for item in reversed(classes):
            definition = self._definitions[item]
            assert isinstance(definition.node, ast.ClassDef)
            dataclass = dataclass or any(
                self.resolve(
                    decorator.func if isinstance(decorator, ast.Call) else decorator,
                    definition.module,
                )
                == "dataclasses.dataclass"
                for decorator in definition.node.decorator_list
            )
            fields.extend(self._declared_fields(definition.node, definition.module))
        names = [item.name for item in fields]
        if name not in names:
            return None
        _, statement, module = fields[names.index(name)]
        default = statement.value
        if isinstance(default, ast.Call):
            return None
        position = names.index(name) if dataclass else None
        return _StoredParameter(name, position, default, module)

    def _declared_fields(
        self, node: ast.ClassDef, module: str
    ) -> Iterator[_DeclaredField]:
        for statement in node.body:
            if not isinstance(statement, ast.AnnAssign) or not isinstance(
                statement.target, ast.Name
            ):
                continue
            annotation = statement.annotation
            if isinstance(annotation, ast.Subscript):
                annotation = annotation.value
            if self.annotation(annotation, module) not in {
                "typing.ClassVar",
                "typing_extensions.ClassVar",
            }:
                yield _DeclaredField(statement.target.id, statement, module)

    def http_request(self, value: SymbolValue) -> bool:
        return value.instance and value.name in _REQUESTS

    def broad_exception(
        self,
        value: SymbolValue,
        expression: ast.expr,
        module: str,
        *,
        env: SymbolEnvironment,
    ) -> bool:
        if not value.instance or value.name not in _BROAD_EXCEPTIONS:
            return False
        return not (
            isinstance(expression, ast.Call)
            and self.resolve(expression.func, module, env) == value.name
        )

    def resolve(
        self,
        node: ast.expr,
        module: str,
        env: SymbolEnvironment | None = None,
        *,
        seen: frozenset[str] = frozenset(),
    ) -> str | None:
        self._touched.add(module)
        env = env or {}
        if env:
            text = self.key(node)
            if text in env:
                return env[text].name or None
        match node:
            case ast.Name(id=name):
                local = f"{module}.{name}"
                if local in self._bindings or local in self._definitions:
                    return self._canonical(local, seen)
                if hasattr(builtins, name):
                    return f"builtins.{name}"
            case ast.Attribute(value=value, attr=attribute):
                return self._resolve_attribute(
                    value, attribute, module, env=env, seen=seen
                )
        return None

    def _resolve_attribute(
        self,
        value: ast.expr,
        attribute: str,
        module: str,
        *,
        env: SymbolEnvironment,
        seen: frozenset[str],
    ) -> str | None:
        parent = self.resolve(value, module, env, seen=seen)
        if parent is None and isinstance(value, ast.Call | ast.Await | ast.Subscript):
            parent = self.infer(value, module, env).name
        getter = self._definitions.get(parent or "")
        if getter is not None and self.getter(getter):
            assert isinstance(getter.node, ast.FunctionDef)
            returns = getter.node.returns
            parent = self.annotation(returns, getter.module) if returns else None
        if parent:
            candidate = self._canonical(f"{parent}.{attribute}", seen)
            if candidate in self._definitions or parent not in self._definitions:
                return candidate
            method = self.method(parent, attribute)
            return method.name if method else candidate
        return None

    def infer(  # noqa: C901, PLR0911, PLR0912 -- one branch per syntax form
        self,
        node: ast.expr,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str] = frozenset(),
        awaited: bool = False,
    ) -> SymbolValue:
        key = self.key(node)
        if key in env:
            return env[key]
        match node:
            case ast.Await():
                value = self.infer(node.value, module, env, seen=seen, awaited=True)
                return value.awaits if value.awaits is not None else value
            case ast.Call():
                return self._infer_call(node, module, env, seen=seen, awaited=awaited)
            case ast.Constant() if node.value is not None:
                return SymbolValue(
                    f"builtins.{type(node.value).__name__}", instance=True
                )
            case ast.JoinedStr():
                return SymbolValue("builtins.str", instance=True)
            case ast.List() | ast.Set():
                return SymbolValue(
                    f"builtins.{type(node).__name__.lower()}",
                    instance=True,
                    element=self._shared(node.elts, module, env, seen=seen),
                )
            case ast.Tuple():
                return SymbolValue("builtins.tuple", instance=True)
            case ast.Dict() if None in node.keys:
                return SymbolValue("builtins.dict", instance=True)
            case ast.Dict():
                item = self._shared(node.values, module, env, seen=seen)
                if (
                    not item
                    and node.values
                    and all(
                        self.origin(value, module, env, seen=seen)
                        for value in node.values
                    )
                ):
                    item = LIBRARY_VALUE
                return SymbolValue(
                    "builtins.dict",
                    instance=True,
                    arguments=("", item) if item else (),
                )
            case ast.ListComp() | ast.SetComp():
                targets: set[str] = set()
                for generator in node.generators:
                    targets.update(
                        item.id
                        for item in ast.walk(generator.target)
                        if isinstance(item, ast.Name)
                    )
                independent = not any(
                    isinstance(item, ast.Name) and item.id in targets
                    for item in ast.walk(node.elt)
                )
                element = (
                    self._shared([node.elt], module, env, seen=seen)
                    if independent
                    else ""
                )
                return SymbolValue(
                    f"builtins.{type(node).__name__[:-4].lower()}",
                    instance=True,
                    element=element,
                )
            case ast.DictComp():
                return SymbolValue("builtins.dict", instance=True)
            case ast.Subscript(value=container, slice=index):
                return self._item(container, index, module, env=env, seen=seen)
            case ast.GeneratorExp():
                return SymbolValue(LIBRARY_VALUE, instance=True)
            case ast.Compare() | ast.UnaryOp(op=ast.Not()):
                return SymbolValue("builtins.bool", instance=True)
            case ast.UnaryOp(operand=operand):
                return self._library_value([operand], module, env, seen=seen)
            case ast.BinOp(left=left, right=right):
                return self._library_value([left, right], module, env, seen=seen)
            case ast.BoolOp(values=values):
                return self._library_value(values, module, env, seen=seen, either=True)
            case ast.IfExp(body=body, orelse=orelse):
                return self._library_value(
                    [body, orelse], module, env, seen=seen, either=True
                )
            case ast.Name() | ast.Attribute():
                return self._infer_name(node, module, env, seen=seen)
        return SymbolValue()

    def _infer_call(  # noqa: C901, PLR0911, PLR0912 -- one branch per kind of callee
        self,
        node: ast.Call,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
        awaited: bool,
    ) -> SymbolValue:
        attribute = self.literal_getattr(node, module, env)
        if attribute is not None:
            return self.infer(attribute, module, env, seen=seen)
        target = self.infer(node.func, module, env, seen=seen)
        if target.returns is not None and not self._states_result(target.name):
            return target.returns
        if target.name == "functools.partial":
            return SymbolValue(target.name, instance=True)
        if target.name == "builtins.type" and len(node.args) == 1:
            return self._class_of(self.infer(node.args[0], module, env, seen=seen))
        copies = target.name in _COPIES and not target.instance
        if copies and len(node.args) == 1 and not isinstance(node.args[0], ast.Starred):
            copied = self.infer(node.args[0], module, env, seen=seen)
            return SymbolValue(target.name, instance=True, element=copied.element)
        view = self._mapping_view(node, module, env, seen=seen)
        if view is not None:
            return view
        stored = self._read_item(node, module, env, seen=seen)
        if stored is not None:
            return stored
        if target.name in _SCOPED_OPEN and not awaited:
            return SymbolValue(
                ASYNC_CONTEXT_MANAGER,
                instance=True,
                arguments=target.arguments[:1],
            )
        receiver_type = target.receiver
        definition = self.definition(target.name)
        if definition and isinstance(definition.node, ast.ClassDef):
            if not target.instance:
                return SymbolValue(
                    definition.name,
                    instance=True,
                    subclassed=target.subclassed,
                    exact=target.exact
                    and self.method(definition.name, "__new__") is None,
                )
            receiver_type = definition.name
            definition = self.method(definition.name, "__call__")
        if definition and isinstance(
            definition.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            if isinstance(definition.node, ast.AsyncFunctionDef) != awaited:
                return SymbolValue()
            if definition.node.returns:
                value = self._returned(
                    definition,
                    definition.node.returns,
                    target.arguments,
                    receiver=receiver_type or "",
                )
                return value if value.name else SymbolValue(instance=True)
        returned = _EXTERNAL_RETURNS.get(target.name)
        if returned and returned[1] == awaited and self.external(target.name):
            return SymbolValue(returned[0], instance=True)
        result = self._query_result(node.func, module, env, seen=seen)
        if result is not None:
            return result
        if not target.instance and self._library_class(target.name):
            return SymbolValue(target.name, instance=True)
        return self._model(node.func, module, env, seen=seen)

    def _model(
        self,
        node: ast.expr,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
    ) -> SymbolValue:
        if not isinstance(node, ast.Attribute) or node.attr not in _MODEL_FACTORIES:
            return SymbolValue()
        model = self.infer(node.value, module, env, seen=seen)
        lineage = self.lineage(model.name) if model.name else None
        if lineage is None or not lineage[1]:
            return SymbolValue()
        return SymbolValue(model.name, instance=True, arguments=model.arguments)

    def _read_item(
        self,
        node: ast.Call,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
    ) -> SymbolValue | None:
        if (
            not isinstance(node.func, ast.Attribute)
            or node.func.attr not in _ITEM_READS
        ):
            return None
        value = self.infer(node.func.value, module, env, seen=seen)
        if not value.instance:
            return None
        defaults = node.args[1:]
        if value.name in _CONTAINERS:
            item = self._stored(value)
        elif (
            value.name == _CONTEXT_VARIABLE
            and node.func.attr == "get"
            and len(value.arguments) == 1
        ):
            item, defaults = _instance_value(value.arguments[0]), node.args
        else:
            return None
        for default in defaults:
            if isinstance(default, ast.Constant) and default.value is None:
                continue
            other = self.infer(default, module, env, seen=seen)
            if (other.name, other.instance) == (item.name, item.instance):
                continue
            library = item.instance and self.library(item.name)
            if not library or not self.origin(default, module, env, seen=seen):
                return SymbolValue()
            item = SymbolValue(LIBRARY_VALUE, instance=True)
        return item

    def _mapping_view(
        self,
        node: ast.Call,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
    ) -> SymbolValue | None:
        if (
            not isinstance(node.func, ast.Attribute)
            or node.func.attr not in {"keys", "values"}
            or node.args
        ):
            return None
        mapping = self.infer(node.func.value, module, env, seen=seen)
        if mapping.name not in _MAPPINGS or len(mapping.arguments) != 2:
            return None
        index = 0 if node.func.attr == "keys" else 1
        return SymbolValue(
            LIBRARY_VALUE, instance=True, element=mapping.arguments[index]
        )

    def _query_result(
        self,
        node: ast.expr,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
    ) -> SymbolValue | None:
        if not isinstance(node, ast.Attribute):
            return None
        receiver = self.infer(node.value, module, env, seen=seen)
        if receiver.name not in _RESULT_TYPES or not self.external(receiver.name):
            return None
        if node.attr in {"unique", "yield_per"}:
            return receiver
        asynchronous = "Async" in receiver.name.rsplit(".", 1)[-1]
        prefix = (
            "sqlalchemy.ext.asyncio.Async" if asynchronous else "sqlalchemy.engine."
        )
        if node.attr == "scalars":
            return SymbolValue(f"{prefix}ScalarResult", instance=True)
        if node.attr == "mappings":
            return SymbolValue(f"{prefix}MappingResult", instance=True)
        return None

    def _infer_name(
        self,
        node: ast.Name | ast.Attribute,
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
    ) -> SymbolValue:
        if isinstance(node, ast.Name):
            local = f"{module}.{node.id}"
            binding = self._bindings.get(local)
            if isinstance(binding, tuple):
                if local in seen:
                    return SymbolValue()
                return self._bound_value(local, binding, seen)
        name = self.resolve(node, module, env)
        if not name or name in seen:
            return SymbolValue()
        binding = self._bindings.get(name)
        if isinstance(binding, tuple):
            return self._bound_value(name, binding, seen)
        if isinstance(node, ast.Attribute):
            return self._infer_attribute(node, name, module, env=env, seen=seen)
        return SymbolValue(name, exact=True)

    def _bound_value(
        self, name: str, binding: tuple[str, ast.expr], seen: frozenset[str]
    ) -> SymbolValue:
        module, node = binding
        annotation = self._annotations.get(name)
        declared = SymbolValue()
        if annotation is not None:
            declared = self.typed(annotation, module)
            if declared.name in _CONTAINERS and (
                declared.item or any(declared.arguments)
            ):
                return declared
        value = self.infer(node, module, {}, seen=seen | {name})
        if value.instance and value.name == declared.name and not value.arguments:
            value = replace(value, arguments=declared.arguments)
        if (
            value.exact
            and self.subclasses(value.name)
            and (
                declared.name not in {"", value.name}
                or name.rpartition(".")[2] in self._global_names(module)
            )
        ):
            value = value.widened()
        if isinstance(node, ast.Dict) and (
            module not in self._trees
            or name.rpartition(".")[2] in self._extended_names(module)
        ):
            return replace(value, arguments=())
        return value

    def _extended_names(self, module: str) -> Set[str]:
        if module not in self._extended:
            self._extended[module] = extended_names(self._trees[module])
        return self._extended[module]

    def _global_names(self, module: str) -> Set[str]:
        if module not in self._globals:
            tree = self._trees.get(module)
            self._globals[module] = global_names(tree) if tree else frozenset()
        return self._globals[module]

    def _infer_attribute(
        self,
        node: ast.Attribute,
        name: str,
        module: str,
        *,
        env: SymbolEnvironment,
        seen: frozenset[str],
    ) -> SymbolValue:
        receiver = self.infer(node.value, module, env, seen=seen)
        if node.attr == "__class__":
            return self._class_of(receiver)
        getter = self._definitions.get(name)
        if getter is not None and self.getter(getter):
            assert isinstance(getter.node, ast.FunctionDef)
            if getter.node.returns is None:
                return SymbolValue()
            return self._returned(
                getter,
                getter.node.returns,
                receiver.arguments,
                receiver=receiver.name,
            )
        field = self.fields(receiver.name).get(node.attr)
        if field is not None:
            return field
        member = self._definitions.get(name)
        bound = (
            receiver.instance
            or member is None
            or member.owner is None
            or self.classmethod(member)
        )
        return SymbolValue(
            name,
            receiver=receiver.name or None,
            arguments=receiver.arguments,
            exact=receiver.exact and bound,
        )

    def _class_of(self, value: SymbolValue) -> SymbolValue:
        known = value.name in self._definitions or self.library(value.name)
        if not value.instance or not known:
            return SymbolValue()
        return SymbolValue(value.name, arguments=value.arguments, subclassed=True)

    def _returned(
        self,
        function: SourceDefinition,
        annotation: ast.expr,
        arguments: tuple[str, ...],
        *,
        receiver: str,
    ) -> SymbolValue:
        bindings = self._type_bindings(function, arguments, receiver or None)
        value = self.typed(annotation, function.module, bindings)
        if value.name in _SELF_TYPES:
            return SymbolValue(receiver, instance=True)
        return value

    def candidate_signature(self, name: str) -> SourceDefinition | None:
        self._touched.add(ProjectFact(Topic.SIGNATURE, name))
        with self._untracked():
            return self.definition(name)

    def definition(self, name: str) -> SourceDefinition | None:
        found = self._definitions.get(name)
        if found is None and ".<local>." in name:
            return next((item for item in self._nested if item.name == name), None)
        return found

    def getter(self, function: SourceDefinition) -> bool:
        return isinstance(function.node, ast.FunctionDef) and any(
            self.resolve(decorator, function.module) in _PROPERTIES
            for decorator in function.node.decorator_list
        )

    def classmethod(self, function: SourceDefinition) -> bool:
        return isinstance(
            function.node, ast.FunctionDef | ast.AsyncFunctionDef
        ) and any(
            self.resolve(decorator, function.module) == "builtins.classmethod"
            for decorator in function.node.decorator_list
        )

    def route_owner(self, node: ast.expr, module: str) -> RouteOwner:
        scope, owner = self.value(node, module)
        scope, owner = self.aliased(owner, scope)
        if isinstance(owner, ast.Attribute) and owner.attr == "sse":
            return RouteOwner(scope, owner.value, "sse")
        return RouteOwner(module, node, "http")

    def value(self, node: ast.expr, module: str) -> tuple[str, ast.expr]:
        seen: set[str] = set()
        while name := self.resolve(node, module):
            if name in seen:
                break
            seen.add(name)
            binding = self._bindings.get(name)
            if binding is None or isinstance(binding, str):
                break
            module, node = binding
        return module, node

    def aliased(self, node: ast.expr, module: str) -> tuple[str, ast.expr]:
        seen: set[str] = set()
        name = f"{module}.{node.id}" if isinstance(node, ast.Name) else ""
        while name and name not in seen:
            seen.add(name)
            binding = self._bindings.get(name)
            if binding is None:
                break
            if isinstance(binding, str):
                name = binding
                continue
            module, node = binding
            self._touched.add(module)
            name = f"{module}.{node.id}" if isinstance(node, ast.Name) else ""
        return module, node

    def typed(
        self,
        node: ast.expr,
        module: str,
        bindings: Mapping[str, str] | None = None,
        *,
        seen: frozenset[int] = frozenset(),
    ) -> SymbolValue:
        name = self.annotation(node, module, bindings=bindings)
        if not name:
            described = self._described_class(node, module, bindings)
            if described is not None:
                return described
            returns = self._callable_result(node, module, seen, bindings=bindings)
            return SymbolValue(returns=returns)
        item = (
            self._stored_class(node, module, bindings) if name in _CONTAINERS else None
        )
        return SymbolValue(
            name,
            instance=True,
            element=self.element(node, module, bindings=bindings),
            arguments=self._type_arguments(node, module, bindings=bindings),
            item=item,
        )

    def _stored_class(
        self, node: ast.expr, module: str, bindings: Mapping[str, str] | None
    ) -> SymbolValue | None:
        outer = self._innermost(node, module, frozenset(), bindings=bindings)
        if outer is None or not isinstance(outer.value, ast.Subscript):
            return None
        container = self.resolve(outer.value.value, outer.module)
        items = subscript_items(outer.value)
        if container in _MAPPINGS:
            items = items[1:]
        elif container in _TUPLES and not is_homogeneous(items):
            return None
        if not items:
            return None
        return self._described_class(items[0], outer.module, outer.parameters)

    def _described_class(
        self, node: ast.expr, module: str, bindings: Mapping[str, str] | None
    ) -> SymbolValue | None:
        inner = self._innermost(node, module, frozenset(), bindings=bindings)
        if (
            inner is None
            or not isinstance(inner.value, ast.Subscript)
            or self.resolve(inner.value.value, inner.module) not in _CLASS_TYPES
        ):
            return None
        name = self.annotation(
            subscript_items(inner.value)[0], inner.module, bindings=inner.parameters
        )
        return SymbolValue(name, subclassed=True) if name else None

    def _states_result(self, name: str) -> bool:
        definition = self._definitions.get(name)
        return definition is not None and (
            isinstance(definition.node, ast.ClassDef)
            or definition.node.returns is not None
        )

    def callable_parameters(self, node: ast.expr, module: str) -> list[SymbolValue]:
        signature = self._callable_signature(node, module, frozenset())
        if signature is None or not isinstance(signature.accepted, ast.List):
            return []
        return [
            self.typed(item, signature.module, signature.bindings, seen=signature.seen)
            for item in signature.accepted.elts
        ]

    def _callable_result(
        self,
        node: ast.expr,
        module: str,
        seen: frozenset[int],
        *,
        bindings: Mapping[str, str] | None = None,
    ) -> SymbolValue | None:
        signature = self._callable_signature(node, module, seen, bindings=bindings)
        if signature is None:
            return None
        return self._called_result(
            signature.returned,
            signature.module,
            signature.bindings,
            seen=signature.seen,
        )

    def _callable_signature(
        self,
        node: ast.expr,
        module: str,
        seen: frozenset[int],
        *,
        bindings: Mapping[str, str] | None = None,
    ) -> CallableSignature | None:
        innermost = self._innermost(node, module, seen, bindings=bindings)
        if innermost is None:
            return None
        module, node, parameters = innermost
        if not isinstance(node, ast.Subscript) or (
            self.resolve(node.value, module) not in _CALLABLES
        ):
            return None
        items = subscript_items(node)
        if len(items) != 2:
            return None
        return CallableSignature(
            module, items[0], items[1], parameters, seen | {id(node)}
        )

    def _innermost(
        self,
        node: ast.expr,
        module: str,
        seen: frozenset[int],
        *,
        bindings: Mapping[str, str] | None,
    ) -> GenericAlias | None:
        parameters = bindings
        step: GenericAlias | None = GenericAlias(module, node, bindings)
        while step is not None:
            module, node, parameters = step
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                try:
                    node = ast.parse(node.value, mode="eval").body
                except SyntaxError:
                    return None
            module, node = self.value(node, module)
            if id(node) in seen:
                return None
            seen = seen | {id(node)}
            step = self._unwrapped(node, module, parameters, seen=seen)
        return GenericAlias(module, node, parameters)

    def _unwrapped(
        self,
        node: ast.expr,
        module: str,
        bindings: Mapping[str, str] | None,
        *,
        seen: frozenset[int],
    ) -> GenericAlias | None:
        members = union_members(node)
        if isinstance(node, ast.Subscript):
            alias = self._generic_alias(node, module, seen, bindings=bindings)
            if alias is not None:
                return alias
            wrapper = self.resolve(node.value, module)
            if wrapper in _TRANSPARENT_ANNOTATIONS:
                return GenericAlias(module, subscript_items(node)[0], bindings)
            if wrapper in _UNIONS:
                members = subscript_items(node)
        required = [
            member
            for member in members
            if not (isinstance(member, ast.Constant) and member.value is None)
        ]
        if len(required) != 1 or required[0] is node:
            return None
        return GenericAlias(module, required[0], bindings)

    def _called_result(
        self,
        node: ast.expr,
        module: str,
        bindings: Mapping[str, str] | None,
        *,
        seen: frozenset[int],
    ) -> SymbolValue | None:
        scope, result = self.value(node, module)
        awaitable = isinstance(result, ast.Subscript) and (
            self.resolve(result.value, scope) in _AWAITABLES
        )
        if isinstance(result, ast.Subscript) and awaitable:
            module, node = scope, subscript_items(result)[-1]
        value = self.typed(node, module, bindings, seen=seen)
        if not value.name and value.returns is None:
            return None
        return SymbolValue(awaits=value) if awaitable else value

    def _generic_alias(
        self,
        node: ast.Subscript,
        module: str,
        seen: frozenset[int],
        *,
        bindings: Mapping[str, str] | None,
    ) -> GenericAlias | None:
        name = self.resolve(node.value, module) or ""
        if not isinstance(self._bindings.get(name), tuple):
            return None
        scope, target = self.value(node.value, module)
        parameters = self._alias_parameters.get(name)
        if parameters is None:
            names = sorted(
                (item for item in ast.walk(target) if isinstance(item, ast.Name)),
                key=lambda item: (item.lineno, item.col_offset),
            )
            parameters = [
                parameter
                for parameter in dict.fromkeys(item.id for item in names)
                if self._type_parameter(parameter, scope)
            ]
        supplied = {
            parameter: self._type_argument(item, module, seen, bindings=bindings)
            for parameter, item in zip(parameters, subscript_items(node), strict=False)
        }
        return GenericAlias(scope, target, supplied)

    def _type_parameter(self, name: str, module: str) -> bool:
        scope, declaration = self.value(ast.Name(id=name), module)
        return (
            isinstance(declaration, ast.Call)
            and self.resolve(declaration.func, scope) in _TYPE_PARAMETERS
        )

    def _type_bindings(
        self,
        method: SourceDefinition,
        arguments: tuple[str, ...],
        receiver: str | None = None,
    ) -> dict[str, str]:
        if method.owner is None:
            return {}
        instance = method.owner if receiver is None else receiver
        return self._inherited_bindings(method.owner, instance, arguments)

    def _inherited_bindings(
        self, owner: str, receiver: str, arguments: tuple[str, ...] = ()
    ) -> dict[str, str]:
        definition = self._definitions.get(receiver)
        if definition is None or not isinstance(definition.node, ast.ClassDef):
            return {}
        parameters = self._type_parameters(definition.node, definition.module)
        bindings = (
            dict(zip(parameters, arguments, strict=True))
            if len(parameters) == len(arguments)
            else {}
        )
        if receiver == owner:
            return bindings
        for base in definition.node.bases:
            items = subscript_items(base) if isinstance(base, ast.Subscript) else []
            parent = base.value if isinstance(base, ast.Subscript) else base
            name = self.resolve(parent, definition.module)
            if name is None or owner not in (self.mro(name) or ()):
                continue
            supplied = tuple(
                self._type_argument(item, definition.module, bindings=bindings)
                for item in items
            )
            return self._inherited_bindings(owner, name, supplied)
        return {}

    def _type_parameters(self, node: ast.ClassDef, module: str) -> list[str]:
        parameters = [
            parameter.name
            for parameter in node.type_params
            if isinstance(parameter, ast.TypeVar | ast.ParamSpec | ast.TypeVarTuple)
        ]
        for base in node.bases:
            if (
                not parameters
                and isinstance(base, ast.Subscript)
                and self.resolve(base.value, module) in _GENERICS | _PROTOCOLS
            ):
                parameters = [
                    item.id
                    for item in subscript_items(base)
                    if isinstance(item, ast.Name)
                ]
        return parameters

    def _type_arguments(  # noqa: PLR0911 -- one branch per syntax form
        self,
        node: ast.expr,
        module: str,
        *,
        bindings: Mapping[str, str] | None = None,
    ) -> tuple[str, ...]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return ()
        if isinstance(node, ast.Name) and bindings and node.id in bindings:
            return ()
        module, node = self.value(node, module)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            members = [
                member
                for member in union_members(node)
                if not (isinstance(member, ast.Constant) and member.value is None)
            ]
            return (
                self._type_arguments(members[0], module, bindings=bindings)
                if len(members) == 1
                else ()
            )
        if not isinstance(node, ast.Subscript):
            return ()
        wrapper = self.resolve(node.value, module)
        arguments = (
            node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        )
        if wrapper in _TRANSPARENT_ANNOTATIONS:
            return self._type_arguments(arguments[0], module, bindings=bindings)
        if wrapper in _UNIONS:
            members = [
                member
                for member in arguments
                if not (isinstance(member, ast.Constant) and member.value is None)
            ]
            return (
                self._type_arguments(members[0], module, bindings=bindings)
                if len(members) == 1
                else ()
            )
        if wrapper in _OPAQUE_ANNOTATIONS:
            return ()
        return tuple(
            self._type_argument(item, module, bindings=bindings) for item in arguments
        )

    def _type_argument(
        self,
        item: ast.expr,
        module: str,
        seen: frozenset[int] = frozenset(),
        *,
        bindings: Mapping[str, str] | None,
    ) -> str:
        if isinstance(item, ast.Constant) and item.value is Ellipsis:
            return "..."
        return self.annotation(item, module, seen, bindings=bindings) or ""

    def annotation(  # noqa: PLR0911 -- one branch per syntax form
        self,
        node: ast.expr,
        module: str,
        seen: frozenset[int] = frozenset(),
        *,
        bindings: Mapping[str, str] | None = None,
    ) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        if isinstance(node, ast.Name) and bindings and node.id in bindings:
            return bindings[node.id] or None
        module, node = self.value(node, module)
        if id(node) in seen:
            return None
        seen = seen | {id(node)}
        match node:
            case ast.Subscript(value=value, slice=index):
                wrapper = self.resolve(value, module)
                arguments = index.elts if isinstance(index, ast.Tuple) else [index]
                if wrapper in _TRANSPARENT_ANNOTATIONS:
                    return self.annotation(
                        arguments[0], module, seen, bindings=bindings
                    )
                if wrapper in _UNIONS:
                    return self._union(arguments, module, seen, bindings=bindings)
                alias = self._generic_alias(node, module, seen, bindings=bindings)
                if alias is not None:
                    return self.annotation(
                        alias.value, alias.module, seen, bindings=alias.parameters
                    )
                return None if wrapper in _OPAQUE_ANNOTATIONS else wrapper
            case ast.BinOp(op=ast.BitOr()):
                return self._union(union_members(node), module, seen, bindings=bindings)
        resolved = self.resolve(node, module)
        return None if resolved in _OPAQUE_ANNOTATIONS else resolved

    def _union(
        self,
        members: list[ast.expr],
        module: str,
        seen: frozenset[int],
        *,
        bindings: Mapping[str, str] | None = None,
    ) -> str | None:
        names = [
            self.annotation(member, module, seen, bindings=bindings)
            for member in members
            if not (isinstance(member, ast.Constant) and member.value is None)
        ]
        if len(set(names)) == 1:
            return names[0]
        if names and all(name and self.library(name) for name in names):
            return LIBRARY_VALUE
        return None

    def element(  # noqa: PLR0911 -- one branch per syntax form
        self,
        node: ast.expr,
        module: str,
        seen: frozenset[int] = frozenset(),
        *,
        bindings: Mapping[str, str] | None = None,
    ) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return ""
        if isinstance(node, ast.Name) and bindings and node.id in bindings:
            return ""
        module, node = self.value(node, module)
        if id(node) in seen:
            return ""
        seen = seen | {id(node)}
        members = (
            union_members(node)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr)
            else None
        )
        if isinstance(node, ast.Subscript):
            wrapper = self.resolve(node.value, module)
            arguments = (
                node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            )
            if wrapper in _TRANSPARENT_ANNOTATIONS:
                return self.element(arguments[0], module, seen, bindings=bindings)
            if wrapper in _UNIONS:
                members = arguments
            elif (
                wrapper in _ITERABLES
                or wrapper in _MAPPINGS
                or (wrapper in _TUPLES and is_homogeneous(arguments))
            ):
                return self.annotation(arguments[0], module, bindings=bindings) or ""
        if members is None:
            return ""
        elements = {
            self.element(member, module, seen, bindings=bindings)
            for member in members
            if not (isinstance(member, ast.Constant) and member.value is None)
        }
        return elements.pop() if len(elements) == 1 else ""

    def _shared(
        self,
        elements: list[ast.expr],
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
    ) -> str:
        names = {
            value.name if value.instance else ""
            for value in (
                self.infer(item, module, env, seen=seen)
                for item in elements
                if not isinstance(item, ast.Starred)
            )
        }
        return names.pop() if len(names) == 1 and len(elements) else ""

    def _item(
        self,
        container: ast.expr,
        index: ast.expr,
        module: str,
        *,
        env: SymbolEnvironment,
        seen: frozenset[str],
    ) -> SymbolValue:
        value = self.infer(container, module, env, seen=seen)
        if not value.instance or not value.name:
            return SymbolValue()
        if isinstance(index, ast.Slice):
            return value if value.name in _ITERABLES | _TUPLES else SymbolValue()
        if value.name in _TUPLES and not value.item and "..." not in value.arguments:
            position = index.value if isinstance(index, ast.Constant) else None
            item = (
                value.arguments[position]
                if isinstance(position, int)
                and not isinstance(position, bool)
                and -len(value.arguments) <= position < len(value.arguments)
                else ""
            )
            return _instance_value(item)
        return self._stored(value)

    def _stored(self, container: SymbolValue) -> SymbolValue:
        if container.item is not None:
            return container.item
        if container.name in _MAPPINGS:
            arguments = container.arguments
            return _instance_value(arguments[1] if len(arguments) == 2 else "")
        known = container.name in _ITERABLES | _TUPLES
        return _instance_value(container.element if known else "")

    def _library_value(
        self,
        operands: list[ast.expr],
        module: str,
        env: SymbolEnvironment,
        *,
        seen: frozenset[str],
        either: bool = False,
    ) -> SymbolValue:
        values = [self.infer(item, module, env, seen=seen) for item in operands]
        names = {value.name for value in values}
        shared = len(names) == 1 and all(value.instance for value in values)
        if shared and (either or self.library(values[0].name)):
            exact = all(value.exact for value in values)
            return values[0] if exact else values[0].widened()
        if all(value.instance and self.library(value.name) for value in values):
            return SymbolValue(LIBRARY_VALUE, instance=True)
        return SymbolValue()

    def _library_class(self, name: str) -> bool:
        if not name or name in _DYNAMIC or not self.library(name):
            return False
        if name.startswith("builtins.") and name.count(".") == 1:
            value = getattr(builtins, name.split(".")[1], None)
            return isinstance(value, type) and value not in {object, type, super}
        return name.rpartition(".")[2][:1].isupper()

    @property
    def members(self) -> frozenset[str]:
        return frozenset(self._member_owners())

    def _signature(self, name: str) -> object:
        definition = self.definition(name)
        if definition is None or not isinstance(
            definition.node, ast.FunctionDef | ast.AsyncFunctionDef
        ):
            return definition
        node = definition.node
        return tuple(ast.dump(item) for item in (node.args, *node.decorator_list))

    def candidates(self, name: str) -> tuple[str, ...]:
        self._touched.add(ProjectFact(Topic.MEMBERS, name))
        return tuple(sorted(self._member_owners().get(name, ())))

    def _member_owners(self) -> dict[str, list[str]]:
        if self._members is None:
            members: dict[str, list[str]] = {}
            with self._untracked():
                for definition in list(self._definitions.values()):
                    if definition.owner:
                        members.setdefault(definition.node.name, []).append(
                            definition.name
                        )
                    elif isinstance(definition.node, ast.ClassDef):
                        attributes = self.reuse(
                            ("attributes", definition.name),
                            definition.module,
                            partial(self._callable_attributes, definition),
                        )
                        for attribute in attributes:
                            members.setdefault(attribute, []).append(
                                f"{definition.name}.{attribute}"
                            )
            self._members = {
                name: list(dict.fromkeys(owners)) for name, owners in members.items()
            }
        return self._members

    def _callable_attributes(self, definition: SourceDefinition) -> list[str]:
        node = definition.node
        assert isinstance(node, ast.ClassDef)
        syntax = self._syntax[definition.module]
        result: list[str] = []
        statements: list[tuple[ast.stmt, str | None]] = [
            (statement, None) for statement in node.body
        ]
        for member in node.body:
            if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and (
                member.args.posonlyargs or member.args.args
            ):
                instance = [*member.args.posonlyargs, *member.args.args][0].arg
                statements.extend(
                    (statement, instance) for statement in syntax.assignments(member)
                )
        for statement, receiver in statements:
            fields: dict[str, SymbolValue] = {}
            self._field(
                statement, definition.module, {}, receiver=receiver, result=fields
            )
            names = assigned_names(statement, receiver)
            for name in (*names, *unpacked_names(statement, receiver)):
                known = fields.get(name)
                if known is None or not (known.instance and self.library(known.name)):
                    result.append(name)
        return result

    def key(self, node: ast.expr) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if node not in self._keys:
            self._keys[node] = ast.unparse(node)
        return self._keys[node]

    def method(self, owner: str, name: str) -> SourceDefinition | None:
        for base in self.mro(owner) or [owner]:
            definition = self._definitions.get(f"{base}.{name}")
            if definition is not None:
                return definition
        return None

    def mro(
        self, name: str, seen: frozenset[str] = frozenset()
    ) -> tuple[str, ...] | None:
        if name in seen:
            return None
        if name in self._mros:
            order, modules = self._mros[name]
            self._touched.update(modules)
            return order
        previous = self._touched
        self._touched = set()
        try:
            resolved = self._mro(name, seen)
            order = tuple(resolved) if resolved is not None else None
            self._mros[name] = order, frozenset(self._touched)
            return order
        finally:
            previous.update(self._touched)
            self._touched = previous

    def _provider(self, name: str, seen: frozenset[str] = frozenset()) -> bool:
        definition = self._definitions.get(name)
        if definition is None or not isinstance(definition.node, ast.ClassDef):
            return False
        for base in definition.node.bases:
            resolved = self.resolve(base, definition.module)
            if resolved in _PROVIDERS:
                return True
            if resolved is None or resolved in seen:
                continue
            if self._provider(resolved, seen | {name}):
                return True
        return False

    def _bound(
        self,
        ports: Mapping[str, list[ProviderBinding]],
        port: str,
        seen: frozenset[str],
    ) -> tuple[str | None, ...]:
        seen = seen | {port}
        self._touched.add(ProjectFact(Topic.IMPLEMENTATIONS, port))
        result: dict[str | None, None] = {}
        for implementation, module, aliased in ports.get(port, []):
            self._touched.add(module)
            followed = (
                self._bound(ports, implementation, seen)
                if aliased and implementation and implementation not in seen
                else ()
            )
            result.update(dict.fromkeys(followed or (implementation,)))
        return tuple(result)

    def _provided(self, node: ast.expr | None, module: str) -> ast.expr | None:
        if isinstance(node, ast.Subscript) and (
            self.resolve(node.value, module) in _ITERATORS
        ):
            if isinstance(node.slice, ast.Tuple):
                return node.slice.elts[0]
            return node.slice
        return node

    def _constructed(self, factory: FunctionNode, module: str) -> list[str | None]:
        def constructor(
            value: ast.expr, assigned: _FactoryEnvironment
        ) -> tuple[str | None, ...]:
            if isinstance(value, ast.Await):
                return self._factory_value(value.value, constructor, assigned)
            if not isinstance(value, ast.Call):
                return (None,)
            if isinstance(value.func, ast.Name) and value.func.id in assigned:
                return (None,)
            return (self._class(value.func, module),)

        assigned: _FactoryEnvironment = {
            name: (annotated,)
            for name, annotated in self._parameter_classes(factory, module).items()
        }
        result, remaining = self._factory_block(factory.body, constructor, assigned)
        if remaining is not None and not is_generator(factory):
            result.append(None)
        return result or [None]

    def _parameter_classes(
        self, factory: FunctionNode, module: str
    ) -> dict[str, str | None]:
        arguments = factory.args
        return {
            arg.arg: self._class_name(arg.annotation, module)
            for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
        }

    def _factory_block(  # noqa: C901, PLR0911, PLR0912 -- one branch per syntax form
        self,
        statements: list[ast.stmt],
        resolve: Callable[[ast.expr, _FactoryEnvironment], tuple[str | None, ...]],
        assigned: _FactoryEnvironment,
    ) -> tuple[list[str | None], _FactoryEnvironment | None]:
        assigned = dict(assigned)
        result: list[str | None] = []
        for statement in statements:
            match statement:
                case ast.Assign(targets=targets, value=value):
                    resolved = self._factory_value(value, resolve, assigned)
                    for target in targets:
                        if not isinstance(target, ast.Name):
                            return [*result, None], None
                        assigned[target.id] = resolved
                case ast.AnnAssign(target=ast.Name(id=name), value=value):
                    if value is not None:
                        assigned[name] = self._factory_value(value, resolve, assigned)
                case ast.Return(value=value):
                    result.extend(self._factory_value(value, resolve, assigned))
                    return result, None
                case ast.Expr(value=ast.Yield(value=value)):
                    result.extend(self._factory_value(value, resolve, assigned))
                case ast.If(test=test, body=body, orelse=orelse):
                    if any(isinstance(node, ast.NamedExpr) for node in ast.walk(test)):
                        return [*result, None], None
                    first, left = self._factory_block(body, resolve, assigned)
                    second, right = self._factory_block(orelse, resolve, assigned)
                    result.extend([*first, *second])
                    if left is None and right is None:
                        return result, None
                    if left is None or right is None:
                        assigned = left if left is not None else right or {}
                    else:
                        assigned = {
                            name: tuple(
                                dict.fromkeys(
                                    (
                                        *left.get(name, (None,)),
                                        *right.get(name, (None,)),
                                    )
                                )
                            )
                            for name in left.keys() | right.keys()
                        }
                case ast.Raise():
                    return result, None
                case (
                    ast.FunctionDef(name=name)
                    | ast.AsyncFunctionDef(name=name)
                    | ast.ClassDef(name=name)
                ):
                    assigned[name] = (None,)
                case ast.Pass():
                    continue
                case ast.Expr(value=value) if not any(
                    isinstance(node, ast.NamedExpr | ast.YieldFrom | ast.Yield)
                    for node in ast.walk(value)
                ):
                    continue
                case _:
                    return [*result, None], None
        return result, assigned

    def _factory_value(
        self,
        value: ast.expr | None,
        resolve: Callable[[ast.expr, _FactoryEnvironment], tuple[str | None, ...]],
        assigned: _FactoryEnvironment,
    ) -> tuple[str | None, ...]:
        match value:
            case None:
                return (None,)
            case ast.Name(id=name) if name in assigned:
                return assigned[name]
            case ast.IfExp(body=body, orelse=orelse):
                return tuple(
                    dict.fromkeys(
                        (
                            *self._factory_value(body, resolve, assigned),
                            *self._factory_value(orelse, resolve, assigned),
                        )
                    )
                )
            case _:
                return resolve(value, assigned)

    def _class_name(self, annotation: ast.expr | None, module: str) -> str | None:
        name = self.annotation(annotation, module) if annotation else None
        definition = self._definitions.get(name or "")
        if definition is not None and isinstance(definition.node, ast.ClassDef):
            return definition.name
        return name if name and name != LIBRARY_VALUE and self.library(name) else None

    def _class(self, node: ast.expr, module: str) -> str | None:
        definition = self._definitions.get(self.resolve(node, module) or "")
        if definition is not None and isinstance(definition.node, ast.ClassDef):
            return definition.name
        return None

    def external(self, name: str) -> bool:
        package = name.partition(".")[0]
        self._touched.add(ProjectFact(Topic.MODULE, package))
        if package not in self._externals:
            self._externals[package] = self._locate(package)
        return self._externals[package]

    def _field(
        self,
        statement: ast.stmt,
        module: str,
        env: SymbolEnvironment,
        *,
        receiver: str | None,
        result: dict[str, SymbolValue],
        bindings: Mapping[str, str] | None = None,
    ) -> None:
        if not isinstance(statement, ast.Assign | ast.AnnAssign):
            return
        names = assigned_names(statement, receiver)
        value = SymbolValue()
        if isinstance(statement, ast.AnnAssign):
            value = self.typed(statement.annotation, module, bindings)
        stated = bool(value.name or value.returns)
        inferable = not stated or receiver is not None
        if names and inferable and statement.value is not None:
            inferred = self.infer(statement.value, module, env)
            value = inferred.declared_as(value) if stated else inferred
        if value.name or value.returns:
            result.update(dict.fromkeys(names, value))
        if not isinstance(statement, ast.Assign):
            return
        for target in statement.targets:
            if not isinstance(target, ast.Tuple | ast.List):
                continue
            values = self.unpack(target, statement.value, module, env=env) or ()
            for element, unpacked in zip(target.elts, values, strict=False):
                name = stored_name(element, receiver)
                if name is not None and (unpacked.name or unpacked.returns):
                    result[name] = unpacked

    def _locate(self, package: str) -> bool:
        if not package.isidentifier() or package in self._paths:
            return False
        if package in sys.builtin_module_names or package in self._declared_externals:
            return True
        try:
            spec = importlib.util.find_spec(package)
        except (ImportError, ValueError):
            return False
        if spec is None:
            return False
        locations = [Path(item) for item in spec.submodule_search_locations or []]
        if not locations and spec.origin and spec.has_location:
            locations.append(Path(spec.origin))
        for location in locations:
            location = location.resolve()
            if any(overlaps_source(location, root) for root in self._roots):
                return False
        return True


def _constructs_receiver(node: ast.Call, site: SourceDefinition | None) -> bool:
    if site is None or not isinstance(
        site.node, ast.FunctionDef | ast.AsyncFunctionDef
    ):
        return False
    first = [*site.node.args.posonlyargs, *site.node.args.args][:1]
    if not first:
        return False
    receiver = first[0].arg
    match node.func:
        case ast.Name(id=name):
            return name == receiver
        case ast.Call(func=ast.Name(id="type"), args=[ast.Name(id=name)]):
            return name == receiver
        case ast.Attribute(attr="__class__", value=ast.Name(id=name)):
            return name == receiver
        case _:
            return False


def _instance_value(name: str) -> SymbolValue:
    return SymbolValue(name, instance=True) if name else SymbolValue()
