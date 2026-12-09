from collections.abc import AsyncIterator
from typing import Annotated, Any

import pytest
from fastapi_canon.integrations.websockets import (
    ProtocolDefinitionError,
    RpcChannel,
    RpcError,
    RpcEventErrorPolicy,
    RpcEventOverflow,
    RpcServer,
)
from fastapi_canon.integrations.websockets.definition import RpcDefinition
from fastapi_canon.integrations.websockets.schema import render_openrpc
from pydantic import Field

from tests.fixtures.websockets import CamelModel


class SharedError(RpcError):
    pass


class LocalError(RpcError):
    pass


class Event(CamelModel):
    value: str


@pytest.mark.parametrize(
    "options",
    [
        {"overflow": "latest"},
        {"on_error": "close"},
        {"buffer": 0},
        {"buffer": True},
        {"overflow": RpcEventOverflow.LATEST, "buffer": 2},
    ],
)
def test_invalid_event_delivery_policy_is_rejected_at_declaration(options):
    with pytest.raises(ProtocolDefinitionError):
        RpcChannel(namespace="events").event(**options)


def test_event_policy_survives_composition_and_openrpc_export():
    channel = RpcChannel(namespace="events")

    @channel.event(
        overflow=RpcEventOverflow.DROP_OLDEST,
        buffer=3,
        on_error=RpcEventErrorPolicy.CLOSE,
    )
    async def log() -> AsyncIterator[Event]:
        yield Event(value="ready")

    session = RpcChannel(namespace="session")
    session.include_channel(channel)
    protocol = session.freeze()
    (event,) = protocol.notifications
    assert event.overflow is RpcEventOverflow.DROP_OLDEST
    assert event.on_error is RpcEventErrorPolicy.CLOSE
    document = render_openrpc(protocol, title="Session")
    (exported,) = document["x-rpc-notifications"]
    assert exported["x-rpc-event-overflow"] == "drop_oldest"
    assert exported["x-rpc-event-buffer"] == 3


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), "5"])
def test_method_deadline_requires_positive_finite_seconds(timeout):
    with pytest.raises(ProtocolDefinitionError, match="timeout"):
        RpcChannel(namespace="limits").method(timeout_seconds=timeout)


def test_method_deadline_keeps_inheritance_distinct_from_explicit_none():
    channel = RpcChannel(namespace="limits")

    @channel.method()
    async def inherited() -> None: ...

    @channel.method(timeout_seconds=None)
    async def unbounded() -> None: ...

    @channel.method(timeout_seconds=5)
    async def bounded() -> None: ...

    first, second, third = channel.freeze().methods
    assert first.timeout_seconds is None and not first.has_timeout
    assert second.timeout_seconds is None and second.has_timeout
    assert third.timeout_seconds == 5 and third.has_timeout


def test_control_method_prefix_is_reserved():
    with pytest.raises(ProtocolDefinitionError):
        RpcChannel(namespace="controls").method("$/cancelRequest")


def test_channel_defaults_and_bare_decorators() -> None:
    channel = RpcChannel(namespace="control", raises=[SharedError])

    @channel.method
    async def ping() -> None: ...

    @channel.method(raises=[LocalError])
    async def other() -> None: ...

    assert channel.namespace == "control"
    assert channel.routes[0].name == "control.ping"
    assert channel.routes[1].raises == (SharedError, LocalError)


def test_event_and_stream_inference() -> None:
    channel = RpcChannel(namespace="events")

    @channel.event
    async def changed() -> AsyncIterator[Event]:
        yield Event(value="x")

    @channel.stream(content_type="image/png")
    async def frames() -> AsyncIterator[bytes]:
        """Published frames."""
        yield b"x"

    assert channel.events[0].payload is Event
    assert channel.streams[0].name == "events.frames"
    assert channel.streams[0].summary == "Published frames."


def test_freeze_prevents_registration() -> None:
    channel = RpcChannel(namespace="")
    channel.freeze()
    with pytest.raises(ProtocolDefinitionError, match="frozen"):
        channel.method()


def test_string_stream_is_a_message_stream() -> None:
    channel = RpcChannel(namespace="files")

    @channel.stream()
    async def text() -> AsyncIterator[str]:
        yield "x"

    assert channel.subscriptions[0].payload is str
    assert channel.streams == ()


def test_child_channels_inherit_namespace_errors_and_scope() -> None:
    root = RpcChannel(namespace="voice", raises=(SharedError,))
    turn = root.child("turn", raises=(LocalError,))

    @root.event()
    async def event() -> AsyncIterator[Event]:
        yield Event(value="root")

    @turn.method()
    async def start() -> None: ...

    protocol = root.freeze()

    assert turn.name == "voice.turn"
    assert turn.namespace == "voice.turn"
    assert turn.raises == (SharedError, LocalError)
    assert protocol.methods[0].name == "voice.turn.start"
    assert protocol.methods[0].raises == (SharedError, LocalError)
    assert protocol.notifications[0].name == "voice.event"


def test_channel_name_defaults_to_namespace() -> None:
    channel = RpcChannel(namespace="voice.turn")

    assert channel.name == "voice.turn"
    assert channel.namespace == "voice.turn"


def test_dotted_names_are_relative_to_the_channel_namespace() -> None:
    channel = RpcChannel(namespace="browser.input", raises=[SharedError])
    nested = channel.child("pointer.touch")

    @channel.method("text.insert")
    async def insert_text() -> None: ...

    @channel.event("text.changed")
    async def text_changed() -> AsyncIterator[Event]:
        yield Event(value="x")

    @channel.stream("text.watch")
    async def watch_text() -> AsyncIterator[Event]:
        yield Event(value="x")

    @channel.stream("screen.frames")
    async def screen_frames() -> AsyncIterator[bytes]:
        yield b""

    protocol = channel.freeze()

    assert protocol.methods[0].name == "browser.input.text.insert"
    assert protocol.methods[0].raises == (SharedError,)
    assert protocol.methods[0].request_name == "InsertTextRequest"
    assert protocol.notifications[0].name == "browser.input.text.changed"
    assert protocol.subscriptions[0].name == "browser.input.text.watch"
    assert protocol.streams[0].name == "browser.input.screen.frames"
    assert nested.namespace == "browser.input.pointer.touch"


@pytest.mark.parametrize("name", ["text..insert", ".insert", "text.", "text.1st", ""])
def test_each_segment_of_a_dotted_name_is_validated(name: str) -> None:
    channel = RpcChannel(namespace="input")

    with pytest.raises(ProtocolDefinitionError, match="Invalid RPC method name"):
        channel.method(name)


def test_dotted_name_and_child_route_cannot_share_a_wire_name() -> None:
    channel = RpcChannel(namespace="input")

    @channel.method("text.insert")
    async def insert_text() -> None: ...

    @channel.child("text").method("insert")
    async def insert() -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate RPC method"):
        channel.freeze()


def test_dotted_name_cannot_turn_an_operation_into_a_namespace() -> None:
    channel = RpcChannel(namespace="input")

    @channel.method
    async def text() -> None: ...

    @channel.method("text.insert")
    async def insert_text() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", channels=(channel,))
    with pytest.raises(ProtocolDefinitionError, match="both an operation"):
        service.freeze()


def test_channel_declarations_are_served_by_its_server() -> None:
    channel = RpcChannel(namespace="room")

    @channel.method
    async def join() -> None: ...

    @channel.event("joined")
    async def joined_events() -> AsyncIterator[Event]:
        yield Event(value="x")

    assert [route.name for route in channel.routes] == ["room.join"]
    assert [event.name for event in channel.events] == ["room.joined"]
    assert isinstance(channel.create_server(), RpcServer)


def test_channel_decorators_declare_server_operations() -> None:
    channel = RpcChannel(namespace="room")

    @channel.method
    async def join() -> None: ...

    @channel.method("leave", summary="Leave the room.")
    async def leave_room() -> None: ...

    @channel.event("joined")
    async def joined_events() -> AsyncIterator[Event]:
        yield Event(value="x")

    @channel.stream
    async def members() -> AsyncIterator[Event]:
        yield Event(value="x")

    @channel.stream(content_type="audio/pcm")
    async def audio() -> AsyncIterator[bytes]:
        yield b""

    assert [route.name for route in channel.routes] == ["room.join", "room.leave"]
    assert channel.routes[1].summary == "Leave the room."
    assert [event.name for event in channel.events] == ["room.joined"]
    assert [item.name for item in channel.subscriptions] == ["room.members"]
    assert [stream.name for stream in channel.streams] == ["room.audio"]


def test_channel_rejects_duplicate_route_names() -> None:
    channel = RpcChannel(namespace="room")

    @channel.method
    async def join() -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="Duplicate RPC route"):

        @channel.method("join")
        async def join_again() -> None: ...


def test_channel_has_no_client_or_server_side() -> None:
    channel = RpcChannel(namespace="room")

    assert not hasattr(channel, "client")
    assert not hasattr(channel, "server")


def test_binary_stream_return_alias_is_inferred() -> None:
    channel = RpcChannel(namespace="files")
    type Frames = AsyncIterator[bytes]

    @channel.stream()
    async def chunks() -> Frames:
        yield b"frame"

    assert channel.streams[0].content_type == "application/octet-stream"
    assert channel.subscriptions == ()


@pytest.mark.parametrize("payload", [Any, bytes | Event])
def test_stream_payload_must_choose_one_framing(payload: Any) -> None:
    channel = RpcChannel(namespace="files")

    async def mixed() -> AsyncIterator[Event]:
        yield Event(value="x")

    mixed.__annotations__["return"] = AsyncIterator[payload]
    with pytest.raises(ProtocolDefinitionError, match="unambiguously"):
        channel.stream()(mixed)
    assert channel.subscriptions == ()
    assert channel.streams == ()


def test_message_stream_retains_payload_validation_metadata() -> None:
    channel = RpcChannel(namespace="values")

    @channel.stream()
    async def positive() -> AsyncIterator[Annotated[int, Field(gt=0)]]:
        yield 1

    from pydantic import TypeAdapter

    assert (
        TypeAdapter(channel.subscriptions[0].payload).json_schema()["exclusiveMinimum"]
        == 0
    )


def test_message_stream_rejects_binary_content_metadata() -> None:
    channel = RpcChannel(namespace="values")

    with pytest.raises(ProtocolDefinitionError, match="Content types"):

        @channel.stream(content_type="application/json")
        async def values() -> AsyncIterator[int]:
            yield 1

    assert channel.subscriptions == ()


def test_subscription_decorator_is_removed() -> None:
    assert not hasattr(RpcChannel(namespace="values"), "subscription")


@pytest.mark.parametrize("suffix", ["open", "cancel"])
def test_stream_control_names_cannot_be_shadowed(suffix: str) -> None:
    channel = RpcChannel(namespace="jobs")

    @channel.stream()
    async def progress() -> AsyncIterator[int]:
        yield 1

    @channel.method("progress." + suffix)
    async def conflicting() -> None:
        pass

    with pytest.raises(ProtocolDefinitionError, match="stream control collides"):
        channel.freeze()


def test_dedicated_channels_name_the_session_of_each_operation() -> None:
    terminal = RpcChannel(namespace="terminal", connection="dedicated")
    tabs = terminal.child("tabs")

    @terminal.method()
    async def write(data: str) -> str:
        return data

    @terminal.event()
    async def resized() -> AsyncIterator[Event]:
        yield Event(value="80x24")

    @terminal.stream()
    async def output() -> AsyncIterator[Event]:
        yield Event(value="$ ")

    @tabs.method()
    async def count() -> int:
        return 1

    app = RpcChannel(namespace="app")
    voice = app.child("voice", connection="dedicated")

    @voice.method()
    async def speak() -> None: ...

    @app.method()
    async def status() -> None: ...

    app.include_channel(terminal)
    definition = RpcDefinition()
    definition.socket("/rpc", channels=[app])
    document = definition.contract(title="Sessions", base_url="ws://x").to_openrpc()
    entries = [
        *document["methods"],
        *document["x-rpc-notifications"],
        *document["x-rpc-streams"],
    ]
    assert {entry["name"]: entry.get("x-rpc-session") for entry in entries} == {
        "app.status": None,
        "app.voice.speak": "app.voice",
        "app.terminal.write": "app.terminal",
        "app.terminal.tabs.count": "app.terminal",
        "app.terminal.resized": "app.terminal",
        "app.terminal.output": "app.terminal",
    }


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"connection": "dedicated"}, "needs a namespace"),
        ({"namespace": "terminal", "connection": "own"}, "shared.*dedicated"),
    ],
)
def test_channel_connection_needs_a_known_mode_and_namespace(
    options: dict[str, Any], message: str
) -> None:
    with pytest.raises(ProtocolDefinitionError, match=message):
        RpcChannel(**options)
