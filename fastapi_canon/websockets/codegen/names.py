from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import chain
from typing import NamedTuple

from .ir import (
    BinaryStreamDecl,
    ClientIr,
    MessageStreamDecl,
    RouteDecl,
    SocketDecl,
    UnsupportedSchemaError,
)

type _Member = RouteDecl | MessageStreamDecl | BinaryStreamDecl | SocketDecl


@dataclass(frozen=True, slots=True)
class NamespaceViewNode:
    path: tuple[str, ...]
    operations: tuple[RouteDecl, ...]
    message_streams: tuple[MessageStreamDecl, ...]
    streams: tuple[BinaryStreamDecl, ...]
    sockets: tuple[SocketDecl, ...]
    children: tuple[NamespaceViewNode, ...]

    @property
    def segment(self) -> str:
        return self.path[-1]


def client_view(ir: ClientIr) -> NamespaceViewNode:
    return _namespace(
        (*ir.operations, *ir.message_streams, *ir.binary_streams, *ir.sockets), ()
    )


class NameBinding(NamedTuple):
    source: str
    identifier: str


def validate_namespace_names(
    nodes: tuple[NamespaceViewNode, ...], identifier: Callable[[str], str]
) -> None:
    for node in nodes:
        values = [
            NameBinding(child.segment, identifier(child.segment))
            for child in node.children
        ]
        values.extend(
            NameBinding(route.wire_name, identifier(route.operation_name))
            for route in node.operations
        )
        values.extend(
            NameBinding(event.wire_name, identifier(event.operation_name))
            for event in node.message_streams
        )
        values.extend(
            NameBinding(stream.wire_name, identifier(stream.operation_name))
            for stream in chain[BinaryStreamDecl | SocketDecl](
                node.streams, node.sockets
            )
        )
        assert_unique_names(f"API path {'.'.join(node.path)}", values)
        validate_namespace_names(node.children, identifier)


def walk_namespaces(
    nodes: tuple[NamespaceViewNode, ...],
) -> Iterable[NamespaceViewNode]:
    for node in nodes:
        yield node
        yield from walk_namespaces(node.children)


def walk_namespaces_postorder(
    nodes: tuple[NamespaceViewNode, ...],
) -> Iterable[NamespaceViewNode]:
    for node in nodes:
        yield from walk_namespaces_postorder(node.children)
        yield node


def assert_unique_names(
    owner: str,
    values: Iterable[NameBinding],
) -> None:
    identifiers: dict[str, str] = {}
    for source, identifier in values:
        previous = identifiers.get(identifier)
        if previous is not None and previous != source:
            raise UnsupportedSchemaError(
                f"{owner} maps both {previous!r} and {source!r} to "
                f"identifier {identifier!r}"
            )
        identifiers[identifier] = source


def snake_case(value: str) -> str:
    parts = _words(value)
    return "_".join(part.lower() for part in parts)


def camel_case(value: str) -> str:
    parts = _words(value)
    if not parts:
        return ""
    first, *rest = parts
    return first.lower() + "".join(part[:1].upper() + part[1:].lower() for part in rest)


def pascal_case(value: str) -> str:
    return "".join(part[:1].upper() + part[1:].lower() for part in _words(value))


def _words(value: str) -> tuple[str, ...]:
    separated = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", value)
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", separated)
    return tuple(part for part in re.split(r"[^A-Za-z0-9]+", separated) if part)


def _namespace(members: Iterable[_Member], path: tuple[str, ...]) -> NamespaceViewNode:
    own: list[_Member] = []
    nested: dict[str, list[_Member]] = {}
    for member in members:
        if member.path == path:
            own.append(member)
        else:
            nested.setdefault(member.path[len(path)], []).append(member)
    return NamespaceViewNode(
        path=path,
        operations=_of_type(own, RouteDecl),
        message_streams=_of_type(own, MessageStreamDecl),
        streams=_of_type(own, BinaryStreamDecl),
        sockets=_of_type(own, SocketDecl),
        children=tuple(
            _namespace(items, (*path, segment)) for segment, items in nested.items()
        ),
    )


def _of_type[T](items: Iterable[object], kind: type[T]) -> tuple[T, ...]:
    return tuple(item for item in items if isinstance(item, kind))
