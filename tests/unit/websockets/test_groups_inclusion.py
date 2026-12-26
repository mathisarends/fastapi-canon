from collections.abc import AsyncIterator

import pytest

from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.groups import OperationGroup, combine_snapshots


def _combined(*namespaces: OperationGroup) -> OperationGroup:
    return combine_snapshots(
        [namespace.snapshot(raises=()) for namespace in namespaces], raises=()
    )


def test_anonymous_groups_have_unprefixed_operations() -> None:
    group = OperationGroup()

    @group.method(name="rename")
    async def rename() -> str:
        return "renamed"

    assert group.name == ""
    assert [method.name for method in group.freeze().methods] == ["rename"]


def test_combined_namespaces_keep_their_names() -> None:
    projects = OperationGroup("projects")
    tasks = projects.namespace("tasks")

    @projects.method(name="rename")
    async def rename() -> None:
        return None

    @tasks.method(name="create")
    async def create() -> None:
        return None

    session = _combined(projects)
    assert [method.name for method in session.freeze().methods] == [
        "projects.rename",
        "projects.tasks.create",
    ]


def test_combining_snapshots_without_freezing_the_source() -> None:
    source = OperationGroup("tasks")

    @source.method(name="first")
    async def first() -> None:
        return None

    session = _combined(source)

    @source.method(name="later")
    async def later() -> None:
        return None

    assert [method.name for method in session.freeze().methods] == ["tasks.first"]
    assert [method.name for method in source.freeze().methods] == [
        "tasks.first",
        "tasks.later",
    ]


def test_a_namespace_cannot_be_listed_twice() -> None:
    source = OperationGroup("tasks")

    @source.method(name="read")
    async def read() -> None:
        return None

    with pytest.raises(ProtocolDefinitionError, match="Duplicate WebSocket operation"):
        _combined(source, source)


def test_operations_cannot_become_included_namespaces() -> None:
    source = OperationGroup("tasks")

    @source.method(name="read")
    async def read() -> None:
        return None

    session = OperationGroup()

    @session.method(name="tasks")
    async def tasks() -> None:
        return None

    with pytest.raises(ProtocolDefinitionError, match="operation namespace"):
        _combined(session, source)


def test_message_stream_names_and_controls_are_composed() -> None:
    source = OperationGroup("projects")

    @source.stream(name="events")
    async def events() -> AsyncIterator[str]:
        yield "updated"

    session = _combined(source)
    assert [stream.name for stream in session.freeze().subscriptions] == [
        "projects.events"
    ]

    controls = OperationGroup()

    @controls.method(name="projects.events.open")
    async def shadow() -> None:
        return None

    with pytest.raises(ProtocolDefinitionError, match="operation namespace"):
        _combined(source, controls)


@pytest.mark.parametrize("namespace", [None, 4, "bad/name", "two..parts"])
def test_namespaces_reject_invalid_names(namespace: object) -> None:
    with pytest.raises(ProtocolDefinitionError, match="namespace"):
        OperationGroup(namespace)  # type: ignore[arg-type]  # Invalid namespace under test.
