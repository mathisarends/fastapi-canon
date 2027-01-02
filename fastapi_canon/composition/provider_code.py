from collections.abc import Iterable, Iterator
from inspect import getattr_static
from types import CodeType, FunctionType, MethodType


def uses_type(source: object, target: type) -> bool:
    followed = {_root_package(source), _root_package(target)}
    pending: list[tuple[object, object]] = [(source, None)]
    seen: set[tuple[int, int]] = set()
    while pending:
        value, owner = pending.pop()
        if (id(value), id(owner)) in seen:
            continue
        seen.add((id(value), id(owner)))
        if value is target:
            return True
        match value:
            case type():
                continue
            case MethodType():
                pending.append((value.__func__, value.__self__))
            case staticmethod() | classmethod():
                pending.append((value.__func__, owner))
            case FunctionType():
                if _root_package(value) in followed:
                    pending.extend(_references(value, owner))
            case _:
                pending.append((getattr_static(value, "__wrapped__", None), owner))
                pending.append((getattr_static(type(value), "__call__", None), value))
    return False


def _root_package(source: object) -> str:
    return str(getattr(source, "__module__", "")).partition(".")[0]


def _references(
    function: FunctionType, owner: object
) -> Iterator[tuple[object, object]]:
    names = frozenset(_names(function.__code__))
    found: list[tuple[object, object]] = [(owner, None)]
    found.extend((value, None) for value in _variables(function, names))
    seen: set[int] = set()
    while found:
        value, holder = found.pop()
        if value is None or id(value) in seen:
            continue
        seen.add(id(value))
        yield value, holder
        found.extend((getattr_static(value, name, None), value) for name in names)


def _variables(function: FunctionType, names: Iterable[str]) -> Iterator[object]:
    yield from (function.__globals__.get(name) for name in names)
    for cell in function.__closure__ or ():
        try:
            yield cell.cell_contents
        except ValueError:
            continue


def _names(code: CodeType) -> Iterator[str]:
    yield from code.co_names
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _names(constant)
