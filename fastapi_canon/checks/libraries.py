import pkgutil
from collections.abc import Iterable, Sequence
from functools import cache
from pathlib import Path


def overlaps_source(location: Path, root: Path) -> bool:
    if root.is_relative_to(location):
        return True
    if not location.is_relative_to(root):
        return False
    if "site-packages" in location.relative_to(root).parts:
        for parent in location.parents:
            if parent == root:
                break
            if (parent / "pyvenv.cfg").is_file():
                return False
    return True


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
