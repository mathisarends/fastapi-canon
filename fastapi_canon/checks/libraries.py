import pkgutil
import sys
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
    names = tuple(names)
    if not set(names).isdisjoint(bases):
        return True
    classes = tuple(filter(None, map(_library_class, names)))
    imported = (base for base in bases if base.partition(".")[0] in sys.modules)
    roots = tuple(filter(None, map(_library_class, imported)))
    return any(issubclass(item, roots) for item in classes)


@cache
def _library_class(name: str) -> type | None:
    try:
        value = pkgutil.resolve_name(name)
    except (ImportError, AttributeError):
        return None
    return value if isinstance(value, type) else None
