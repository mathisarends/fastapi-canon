from collections.abc import Mapping
from enum import Enum, auto
from types import MappingProxyType

_ARGUMENTS: Mapping[str, frozenset[int | str]] = MappingProxyType(
    {
        "TypeAdapter": frozenset({0}),
        "accumulate": frozenset({1, "func"}),
        "add_done_callback": frozenset({0}),
        "add_job": frozenset({0}),
        "add_task": frozenset({0}),
        "apply_async": frozenset({0}),
        "bisect": frozenset({"key"}),
        "bisect_left": frozenset({"key"}),
        "bisect_right": frozenset({"key"}),
        "builtins.filter": frozenset({0}),
        "call_at": frozenset({1}),
        "call_later": frozenset({1}),
        "call_soon": frozenset({0}),
        "call_soon_threadsafe": frozenset({0}),
        "cattrs.structure": frozenset({1, "cl"}),
        "contextvars.Context.run": frozenset({0}),
        "contextvars.copy_context.run": frozenset({0}),
        "dacite.from_dict": frozenset({0, "data_class"}),
        "defaultdict": frozenset({0}),
        "dishka.AsyncContainer.get": frozenset({0, "dependency_type"}),
        "dishka.Container.get": frozenset({0, "dependency_type"}),
        "dropwhile": frozenset({0}),
        "filterfalse": frozenset({0}),
        "functools.cache": frozenset({0}),
        "functools.lru_cache": frozenset({0}),
        "groupby": frozenset({1, "key"}),
        "insort": frozenset({"key"}),
        "insort_left": frozenset({"key"}),
        "insort_right": frozenset({"key"}),
        "map": frozenset({0}),
        "max": frozenset({"key"}),
        "min": frozenset({"key"}),
        "msgspec.convert": frozenset({1, "type"}),
        "msgspec.json.decode": frozenset({"type"}),
        "nlargest": frozenset({"key"}),
        "nsmallest": frozenset({"key"}),
        "parse_obj_as": frozenset({0}),
        "partial": frozenset({0}),
        "reduce": frozenset({0}),
        "run_in_executor": frozenset({1}),
        "run_in_threadpool": frozenset({0}),
        "run_sync": frozenset({0}),
        "sort": frozenset({"key"}),
        "sorted": frozenset({"key"}),
        "starmap": frozenset({0}),
        "start_soon": frozenset({0}),
        "submit": frozenset({0}),
        "takewhile": frozenset({0}),
        "to_thread": frozenset({0}),
    }
)
_KEYWORDS = frozenset(
    {
        "callback",
        "cls",
        "factory",
        "func",
        "function",
        "initializer",
        "target",
    }
)
_KEYWORD_SUFFIXES = ("_factory", "_hook")
_KNOWN_PACKAGES = frozenset(
    {
        "bisect",
        "builtins",
        "collections",
        "contextlib",
        "copy",
        "dataclasses",
        "heapq",
        "inspect",
        "itertools",
        "logging",
        "sqlalchemy",
        "sqlmodel",
        "structlog",
        "typing",
        "typing_extensions",
    }
)
_UNTYPED_RECEIVER = "builtins.object."


class ArgumentUse(Enum):
    CALLED = auto()
    KEPT = auto()
    UNKNOWN = auto()


def argument_use(name: str, position: int | str | None) -> ArgumentUse:
    if isinstance(position, str) and position.endswith(_KEYWORD_SUFFIXES):
        return ArgumentUse.CALLED
    called = _ARGUMENTS.get(name) or _ARGUMENTS.get(name.rpartition(".")[2])
    if called is not None and position in called:
        return ArgumentUse.CALLED
    known = name.partition(".")[0] in _KNOWN_PACKAGES
    if known and not name.startswith(_UNTYPED_RECEIVER):
        return ArgumentUse.KEPT
    return ArgumentUse.CALLED if position in _KEYWORDS else ArgumentUse.UNKNOWN
