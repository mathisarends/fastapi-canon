import re
from dataclasses import dataclass

from fastapi_canon.codegen.errors import ClientNameError
from fastapi_canon.codegen.operations import SdkOperations

from .operations import SdkOperation

_RESOURCE_MEMBERS = frozenset({"http", "signal", "sse", "websocket"})
_SESSION_MEMBERS = frozenset({"state", "closed", "close"})
type Namespace = dict[str, SdkOperation | SessionNamespace | Namespace]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionNamespace:
    members: Namespace


def namespace(operations: list[SdkOperation], names: SdkOperations) -> Namespace:
    tree: Namespace = {}
    for operation in operations:
        source = operation.source
        path = names.resolve(source, operation.path, operation.session)
        if not all(re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$]*", p) for p in path):
            raise ClientNameError(
                f"Invalid client name for {source}: {'.'.join(path)!r}"
            )
        if (
            len(path) < 2
            or path[0] == "close"
            or any(
                part in {"__proto__", "prototype", "constructor", "then"}
                for part in path
            )
            or not _RESOURCE_MEMBERS.isdisjoint(path[1:])
        ):
            raise ClientNameError(
                f"Reserved or ungrouped client path for {source}: {'.'.join(path)}"
            )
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
                f"Client member collision at {'.'.join(path)} ({source}); set operation-names"
            )
        node[local[-1]] = operation
        if operation.url:
            names.reserve(".".join(path) + "Url", source)
            node[local[-1] + "Url"] = operation.url
    folded_names = {name.casefold() for name in tree}
    if len(folded_names) != len(tree):
        raise ClientNameError(
            "Client feature directory names collide on a case-insensitive filesystem"
        )
    return tree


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
