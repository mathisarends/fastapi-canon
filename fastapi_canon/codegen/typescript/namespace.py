from dataclasses import dataclass, replace

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.identifiers import typescript_identifier
from fastapi_canon.codegen.operations import SdkOperations

from .operations import SdkOperation

_SESSION_MEMBERS = frozenset({"state", "closed", "close"})
type Namespace = dict[str, SdkOperation | SessionNamespace | Namespace]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionNamespace:
    members: Namespace


def namespace(operations: list[SdkOperation], names: SdkOperations) -> Namespace:
    tree: Namespace = {}
    for operation in operations:
        source = operation.source
        path, problem_name = names.resolve(
            source, operation.path, operation.session, map_alias=_alias_path
        )
        _validate_path(path, source)
        if problem_name:
            operation = replace(operation, problem_type=problem_name + "Problem")
        node = tree
        local = path
        if root := operation.session:
            if (
                len(path) <= len(root)
                or path[: len(root)] != root
                or path[len(root)] in _SESSION_MEMBERS
            ):
                raise ClientNameError(
                    f"Session operation {source} must stay inside "
                    f"{'.'.join(root)}, without a state, closed or close "
                    f"member: {'.'.join(path)}"
                )
            node = _descend(tree, root, path=path, source=source)
            session = node.setdefault("connect", SessionNamespace(members={}))
            if not isinstance(session, SessionNamespace):
                raise ClientNameError(
                    f"Client member collision at {'.'.join(root)}.connect ({source})"
                )
            node, local = session.members, path[len(root) :]
        node = _descend(node, local[:-1], path=path, source=source)
        if local[-1] in node:
            raise ClientNameError(
                f"Client member collision at {'.'.join(path)} ({source}); set "
                "operation-names"
            )
        node[local[-1]] = operation
        if operation.url:
            names.reserve(".".join(path) + "Url", source)
            node[local[-1] + "Url"] = operation.url
    directories = [name for name, value in tree.items() if isinstance(value, dict)]
    folded = {name.casefold() for name in directories}
    if len(folded) != len(directories):
        raise ClientNameError(
            "Client namespace file names collide on a case-insensitive filesystem"
        )
    return tree


def _alias_path(path: tuple[str, ...], source: str) -> tuple[str, ...]:
    _validate_path(path, source)
    return tuple(map(typescript_identifier, path))


def _validate_path(path: tuple[str, ...], source: str) -> None:
    if not all(p.replace("$", "_").isidentifier() for p in path):
        raise ClientNameError(f"Invalid client name for {source}: {'.'.join(path)!r}")
    if (
        path[0] == "close"
        or path[0].casefold() == "_root"
        or any(
            part in {"__proto__", "prototype", "constructor", "then"} for part in path
        )
    ):
        raise ClientNameError(f"Reserved client path for {source}: {'.'.join(path)}")


def _descend(
    node: Namespace, parts: tuple[str, ...], *, path: tuple[str, ...], source: str
) -> Namespace:
    for part in parts:
        child = node.setdefault(part, {})
        if not isinstance(child, dict):
            raise ClientNameError(
                f"Client namespace collision at {'.'.join(path)} ({source})"
            )
        node = child
    return node
