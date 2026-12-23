import pkgutil
from collections.abc import Iterable, Sequence
from functools import cache


def inherits(names: Iterable[str], bases: Sequence[str]) -> bool:
    roots = tuple(filter(None, map(_library_class, bases)))
    return any(
        item is not None and issubclass(item, roots)
        for item in map(_library_class, names)
    )


@cache
def _library_class(name: str) -> type | None:
    try:
        value = pkgutil.resolve_name(name)
    except (ImportError, AttributeError):
        return None
    return value if isinstance(value, type) else None
