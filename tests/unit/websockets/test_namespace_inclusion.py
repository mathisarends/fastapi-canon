from collections.abc import AsyncIterator

import pytest
from fastapi_canon import WebSocketNamespace
from fastapi_canon.websockets.errors import ProtocolDefinitionError


def test_anonymous_groups_have_unprefixed_operations() -> None:
    group = WebSocketNamespace()

    @group.method("rename")
    async def rename() -> str:
        return "renamed"

    assert group.name == ""
    assert [method.name for method in group.freeze().methods] == ["rename"]


def test_included_groups_keep_their_namespace_under_the_parent() -> None:
    projects = WebSocketNamespace("projects")
    tasks = projects.namespace("tasks")

    @projects.method("rename")
    async def rename() -> None:
        return None

    @tasks.method("create")
    async def create() -> None:
        return None

    session = WebSocketNamespace()
    session.include_namespace(projects)
    workspace = WebSocketNamespace("workspace")
    workspace.include_namespace(projects)
    assert [method.name for method in session.freeze().methods] == [
        "projects.rename",
        "projects.tasks.create",
    ]
    assert [method.name for method in workspace.freeze().methods] == [
        "workspace.projects.rename",
        "workspace.projects.tasks.create",
    ]


def test_inclusion_snapshots_without_freezing_the_source() -> None:
    source = WebSocketNamespace("tasks")

    @source.method("first")
    async def first() -> None:
        return None

    session = WebSocketNamespace()
    session.include_namespace(source)

    @source.method("later")
    async def later() -> None:
        return None

    assert [method.name for method in session.freeze().methods] == ["tasks.first"]
    assert [method.name for method in source.freeze().methods] == [
        "tasks.first",
        "tasks.later",
    ]


def test_duplicate_inclusion_fails_atomically() -> None:
    source = WebSocketNamespace("tasks")

    @source.method("read")
    async def read() -> None:
        return None

    session = WebSocketNamespace()
    session.include_namespace(source)
    with pytest.raises(ProtocolDefinitionError, match="Duplicate RPC route"):
        session.include_namespace(source)
    assert [method.name for method in session.freeze().methods] == ["tasks.read"]


def test_operations_cannot_become_included_namespaces() -> None:
    source = WebSocketNamespace("tasks")

    @source.method("read")
    async def read() -> None:
        return None

    session = WebSocketNamespace()

    @session.method("tasks")
    async def tasks() -> None:
        return None

    with pytest.raises(ProtocolDefinitionError, match="operation namespace"):
        session.include_namespace(source)
    assert [method.name for method in session.freeze().methods] == ["tasks"]


def test_message_stream_names_and_controls_are_composed() -> None:
    source = WebSocketNamespace("projects")

    @source.stream("events")
    async def events() -> AsyncIterator[str]:
        yield "updated"

    session = WebSocketNamespace()
    session.include_namespace(source)

    async def shadow() -> None:
        return None

    with pytest.raises(ProtocolDefinitionError, match="Duplicate RPC route"):
        session.method("projects.events.open")(shadow)
    assert [stream.name for stream in session.freeze().subscriptions] == [
        "projects.events"
    ]


def test_groups_cannot_include_themselves() -> None:
    group = WebSocketNamespace()
    with pytest.raises(ProtocolDefinitionError, match="itself"):
        group.include_namespace(group)
    assert group.children == ()


@pytest.mark.parametrize("namespace", [None, 4, "bad/name", "two..parts"])
def test_namespaces_reject_invalid_names(namespace: object) -> None:
    with pytest.raises(ProtocolDefinitionError, match="namespace"):
        WebSocketNamespace(namespace)  # type: ignore[arg-type]  # Invalid namespace under test.
