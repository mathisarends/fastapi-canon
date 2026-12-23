from collections.abc import AsyncIterator
from typing import Annotated, Any

import pytest
from fastapi_canon import Error, WebSocket, WebSocketNamespace
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.namespace import binary_stream
from fastapi_canon.websockets.server import WebSocketServer
from pydantic import Field

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import server_for
from tests.fixtures.websockets import CamelModel


@pytest.mark.parametrize("path", ["relative", "/ws?token", "/{id}/{id}", "/{id}}"])
def test_endpoint_rejects_invalid_paths_at_declaration(path: str) -> None:
    with pytest.raises(ProtocolDefinitionError, match="path"):
        WebSocket(path, namespaces=[])


@pytest.mark.parametrize("option", ["namespace", "default_namespace", "connection"])
def test_websocket_takes_namespaces_only_as_a_list(option: str) -> None:
    with pytest.raises(TypeError, match=f"Unexpected WebSocket option '{option}'"):
        WebSocket("/ws", namespaces=[], **{option: "tasks"})


def test_an_endpoint_cannot_be_mounted_as_a_group() -> None:
    first = WebSocket("/first", namespaces=[])
    with pytest.raises(ProtocolDefinitionError, match="WebSocketNamespace"):
        WebSocket("/second", namespaces=[first])


SHARED_ERROR = Error(error=LookupError, status=404, code="shared")
LOCAL_ERROR = Error(error=PermissionError, status=403, code="local")


class Event(CamelModel):
    value: str


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), "5"])
def test_method_deadline_requires_positive_finite_seconds(timeout):
    with pytest.raises(ProtocolDefinitionError, match="timeout"):
        WebSocketNamespace("limits").method(timeout_seconds=timeout)


def test_method_deadline_keeps_inheritance_distinct_from_explicit_none():
    group = WebSocketNamespace("limits")

    @group.method()
    async def inherited() -> None: ...

    @group.method(timeout_seconds=None)
    async def unbounded() -> None: ...

    @group.method(timeout_seconds=5)
    async def bounded() -> None: ...

    first, second, third = group.freeze().methods
    assert first.timeout_seconds is None and not first.has_timeout
    assert second.timeout_seconds is None and second.has_timeout
    assert third.timeout_seconds == 5 and third.has_timeout


def test_control_method_prefix_is_reserved():
    with pytest.raises(ProtocolDefinitionError):
        WebSocketNamespace("controls").method("$/cancelRequest")


def test_group_defaults_and_bare_decorators() -> None:
    group = WebSocketNamespace("control", raises=[SHARED_ERROR])

    @group.method
    async def ping() -> None: ...

    @group.method(raises=[LOCAL_ERROR])
    async def other() -> None: ...

    assert group.name == "control"
    assert group.routes[0].name == "control.ping"
    assert group.routes[1].raises == (SHARED_ERROR, LOCAL_ERROR)


def test_message_and_binary_stream_inference() -> None:
    group = WebSocketNamespace("events")

    @group.stream
    async def changed() -> AsyncIterator[Event]:
        yield Event(value="x")

    @binary_stream(group, content_type="image/png")
    async def frames() -> AsyncIterator[bytes]:
        # smelt: ignore-next[layout/forbidden-docstring] -- read as the summary
        """Published frames."""
        yield b"x"

    assert group.streams[0].payload is Event
    assert group.freeze().streams[0].name == "events.frames"
    assert group.freeze().streams[0].summary == "Published frames."


def test_namespace_rejects_binary_handlers_before_mount():
    group = WebSocketNamespace("files")

    with pytest.raises(ProtocolDefinitionError, match=r"@router\.stream"):

        @group.stream()
        async def frames() -> AsyncIterator[bytes]:
            yield b"frame"

    assert group.streams == ()


def test_freeze_prevents_registration() -> None:
    group = WebSocketNamespace("")
    group.freeze()
    with pytest.raises(ProtocolDefinitionError, match="frozen"):
        group.method()


def test_string_stream_is_a_message_stream() -> None:
    group = WebSocketNamespace("files")

    @group.stream()
    async def text() -> AsyncIterator[str]:
        yield "x"

    assert group.streams[0].payload is str
    assert group.freeze().streams == ()


def test_child_groups_inherit_namespace_errors() -> None:
    root = WebSocketNamespace("voice", raises=(SHARED_ERROR,))
    turn = root.namespace("turn", raises=(LOCAL_ERROR,))

    @root.stream()
    async def event() -> AsyncIterator[Event]:
        yield Event(value="root")

    @turn.method()
    async def start() -> None: ...

    protocol = root.freeze()

    assert turn.name == "voice.turn"
    assert turn.raises == (SHARED_ERROR, LOCAL_ERROR)
    assert protocol.methods[0].name == "voice.turn.start"
    assert protocol.methods[0].raises == (SHARED_ERROR, LOCAL_ERROR)
    assert protocol.subscriptions[0].name == "voice.event"


def test_namespace_name_preserves_dotted_paths() -> None:
    group = WebSocketNamespace("voice.turn")

    assert group.name == "voice.turn"


def test_dotted_names_are_relative_to_the_namespace() -> None:
    group = WebSocketNamespace("browser.input", raises=[SHARED_ERROR])
    nested = group.namespace("pointer.touch")

    @group.method("text.insert")
    async def insert_text() -> None: ...

    @group.stream("text.watch")
    async def watch_text() -> AsyncIterator[Event]:
        yield Event(value="x")

    @binary_stream(group, "screen.frames")
    async def screen_frames() -> AsyncIterator[bytes]:
        yield b""

    protocol = group.freeze()

    assert protocol.methods[0].name == "browser.input.text.insert"
    assert protocol.methods[0].raises == (SHARED_ERROR,)
    assert protocol.methods[0].request_name == "InsertTextRequest"
    assert protocol.subscriptions[0].name == "browser.input.text.watch"
    assert protocol.streams[0].name == "browser.input.screen.frames"
    assert nested.name == "browser.input.pointer.touch"


@pytest.mark.parametrize("name", ["text..insert", ".insert", "text.", "text.1st", ""])
def test_each_segment_of_a_dotted_name_is_validated(name: str) -> None:
    group = WebSocketNamespace("input")

    with pytest.raises(ProtocolDefinitionError, match="Invalid WebSocket method name"):
        group.method(name)


def test_dotted_name_and_child_route_cannot_share_a_wire_name() -> None:
    group = WebSocketNamespace("input")

    @group.method("text.insert")
    async def insert_text() -> None: ...

    @group.namespace("text").method("insert")
    async def insert() -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate WebSocket method"):
        group.freeze()


def test_dotted_name_cannot_turn_an_operation_into_a_namespace() -> None:
    group = WebSocketNamespace("input")

    @group.method
    async def text() -> None: ...

    @group.method("text.insert")
    async def insert_text() -> None: ...

    service = ServiceDefinition()
    service.socket("/ws", namespaces=(group,))
    with pytest.raises(ProtocolDefinitionError, match="both an operation"):
        service.freeze()


def test_group_declarations_are_served_by_its_server() -> None:
    group = WebSocketNamespace("room")

    @group.method
    async def join() -> None: ...

    @group.stream("joined")
    async def joined_events() -> AsyncIterator[Event]:
        yield Event(value="x")

    assert [route.name for route in group.routes] == ["room.join"]
    assert [item.name for item in group.streams] == ["room.joined"]
    assert isinstance(server_for(group), WebSocketServer)


def test_group_decorators_declare_server_operations() -> None:
    group = WebSocketNamespace("room")

    @group.method
    async def join() -> None: ...

    @group.method("leave", summary="Leave the room.")
    async def leave_room() -> None: ...

    @group.stream
    async def members() -> AsyncIterator[Event]:
        yield Event(value="x")

    @binary_stream(group, content_type="audio/pcm")
    async def audio() -> AsyncIterator[bytes]:
        yield b""

    assert [route.name for route in group.routes] == ["room.join", "room.leave"]
    assert group.routes[1].summary == "Leave the room."
    assert [item.name for item in group.streams] == ["room.members"]
    assert [stream.name for stream in group.freeze().streams] == ["room.audio"]


def test_group_rejects_duplicate_route_names() -> None:
    group = WebSocketNamespace("room")

    @group.method
    async def join() -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate WebSocket route"):

        @group.method("join")
        async def join_again() -> None: ...


def test_group_has_no_client_or_server_side() -> None:
    group = WebSocketNamespace("room")

    assert not hasattr(group, "client")
    assert not hasattr(group, "server")


def test_binary_stream_return_alias_is_inferred() -> None:
    group = WebSocketNamespace("files")
    type Frames = AsyncIterator[bytes]

    @binary_stream(group)
    async def chunks() -> Frames:
        yield b"frame"

    assert group.freeze().streams[0].content_type == "application/octet-stream"
    assert group.streams == ()


@pytest.mark.parametrize("payload", [Any, bytes | Event])
def test_stream_payload_must_choose_one_framing(payload: Any) -> None:
    group = WebSocketNamespace("files")

    async def mixed() -> AsyncIterator[Event]:
        yield Event(value="x")

    mixed.__annotations__["return"] = AsyncIterator[payload]
    with pytest.raises(ProtocolDefinitionError, match="unambiguously"):
        group.stream()(mixed)
    assert group.streams == ()


def test_message_stream_retains_payload_validation_metadata() -> None:
    group = WebSocketNamespace("values")

    @group.stream()
    async def positive() -> AsyncIterator[Annotated[int, Field(gt=0)]]:
        yield 1

    from pydantic import TypeAdapter

    assert TypeAdapter(group.streams[0].payload).json_schema()["exclusiveMinimum"] == 0


def test_message_stream_rejects_binary_content_metadata() -> None:
    group = WebSocketNamespace("values")

    with pytest.raises(TypeError, match="content_type"):
        options: dict[str, Any] = {"content_type": "application/json"}
        group.stream(**options)

    assert group.streams == ()


def test_subscription_decorator_is_removed() -> None:
    assert not hasattr(WebSocketNamespace("values"), "subscription")


@pytest.mark.parametrize("suffix", ["open", "cancel"])
def test_stream_control_names_cannot_be_shadowed(suffix: str) -> None:
    group = WebSocketNamespace("jobs")

    @group.stream()
    async def progress() -> AsyncIterator[int]:
        yield 1

    @group.method("progress." + suffix)
    async def conflicting() -> None:
        pass

    with pytest.raises(ProtocolDefinitionError, match="stream control collides"):
        group.freeze()


def test_dedicated_groups_name_the_session_of_each_operation() -> None:
    terminal = WebSocketNamespace("terminal", connection="dedicated")
    tabs = terminal.namespace("tabs")

    @terminal.method()
    async def write(data: str) -> str:
        return data

    @terminal.stream()
    async def resized() -> AsyncIterator[Event]:
        yield Event(value="80x24")

    @terminal.stream()
    async def output() -> AsyncIterator[Event]:
        yield Event(value="$ ")

    @tabs.method()
    async def count() -> int:
        return 1

    app = WebSocketNamespace("app")
    voice = app.namespace("voice", connection="dedicated")

    @voice.method()
    async def speak() -> None: ...

    @app.method()
    async def status() -> None: ...

    definition = ServiceDefinition()
    definition.socket("/ws", namespaces=[app, terminal])
    document = contract_of(definition, title="Sessions", base_url="ws://x").to_openrpc()
    entries = [
        *document["methods"],
        *document["x-canon-streams"],
    ]
    assert {entry["name"]: entry.get("x-canon-session") for entry in entries} == {
        "app.status": None,
        "app.voice.speak": "app.voice",
        "terminal.write": "terminal",
        "terminal.tabs.count": "terminal",
        "terminal.resized": "terminal",
        "terminal.output": "terminal",
    }


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"connection": "dedicated"}, "needs a namespace"),
        ({"name": "terminal", "connection": "own"}, "shared.*dedicated"),
    ],
)
def test_dedicated_connection_needs_a_known_mode_and_name(
    options: dict[str, Any], message: str
) -> None:
    with pytest.raises(ProtocolDefinitionError, match=message):
        WebSocketNamespace(**options)
