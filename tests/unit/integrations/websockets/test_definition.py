import pytest
from fastapi_canon import Error
from fastapi_canon.integrations.websockets import (
    ProtocolDefinitionError,
    RpcChannel,
    RpcLimits,
)
from fastapi_canon.integrations.websockets.definition import RpcDefinition


def test_endpoint_matching_and_static_priority() -> None:
    dynamic = RpcChannel(namespace="dynamic")
    static = RpcChannel(namespace="static")
    service = RpcDefinition()
    service.socket("/items/{item_id}", channels=(dynamic,), name="item")
    expected = service.socket("/items/special", channels=(static,), name="special")
    endpoint, values = service.match("/items/special")
    assert endpoint is expected
    assert values == {}
    assert service.match("/items/a%20b")[1] == {"item_id": "a b"}


@pytest.mark.parametrize("path", ["rpc", "/rpc/", "/a//b", "/rpc?q=1", "/rpc#x"])
def test_invalid_paths(path: str) -> None:
    with pytest.raises(ProtocolDefinitionError):
        RpcDefinition().socket(path, channels=(RpcChannel(namespace="channel"),))


def test_channel_cannot_be_mounted_twice() -> None:
    channel = RpcChannel(namespace="control")
    service = RpcDefinition()
    service.socket("/one", channels=(channel,))
    with pytest.raises(ProtocolDefinitionError, match="only be mounted once"):
        service.socket("/two", channels=(channel,))


def test_endpoints_record_their_declared_context() -> None:
    class Session:
        pass

    service = RpcDefinition()
    session = service.socket(
        "/session", channels=(RpcChannel(namespace="session"),), context=Session
    )
    plain = service.socket("/plain", channels=(RpcChannel(namespace="plain"),))

    assert session.context is Session
    assert plain.context is None
    with pytest.raises(ProtocolDefinitionError, match="context must be a class"):
        service.socket(
            "/invalid",
            channels=(RpcChannel(namespace="invalid"),),
            context="Session",  # type: ignore[arg-type]  # String context under test.
        )


def test_service_freezes_channels() -> None:
    channel = RpcChannel(namespace="control")
    service = RpcDefinition()
    service.socket("/rpc", channels=(channel,))
    service.freeze()
    with pytest.raises(ProtocolDefinitionError, match="frozen"):
        service.socket("/other", channels=(RpcChannel(namespace="other"),))


def test_endpoints_inherit_and_override_serve_configuration() -> None:
    def default_mapper(error: Exception):
        return None

    def endpoint_mapper(error: Exception):
        return None

    default_limits = RpcLimits(max_concurrency=4)
    endpoint_limits = RpcLimits(max_concurrency=2)
    service = RpcDefinition(error_mapper=default_mapper, limits=default_limits)
    inherited = service.socket(
        "/one", channels=(RpcChannel(namespace="one"),), name="one"
    )
    overridden = service.socket(
        "/two",
        channels=(RpcChannel(namespace="two"),),
        name="two",
        error_mapper=endpoint_mapper,
        limits=endpoint_limits,
    )

    assert inherited.error_mapper is default_mapper
    assert inherited.limits is default_limits
    assert overridden.error_mapper is endpoint_mapper
    assert overridden.limits is endpoint_limits


def test_mounting_a_root_channel_includes_its_children() -> None:
    root = RpcChannel(namespace="voice")
    turn = root.child("turn")

    @turn.method()
    async def start() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", channels=(root,))

    assert service.protocol.methods[0].name == "voice.turn.start"


def test_method_names_collide_across_channels() -> None:
    first = RpcChannel(namespace="room")
    second = RpcChannel(namespace="room")

    @first.method("play")
    async def play() -> None: ...

    @second.method("play")
    async def play_again() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", channels=(first, second))

    with pytest.raises(ProtocolDefinitionError, match="Duplicate RPC name"):
        service.freeze()


def test_overlapping_raises_preserve_per_method_errors() -> None:
    rooms = RpcChannel(namespace="rooms")
    missing = Error(KeyError, status=404, code="missing")
    locked = Error(PermissionError, status=403, code="locked")

    @rooms.method(raises=[missing])
    async def read() -> None: ...

    @rooms.method(raises=[missing, locked])
    async def update() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", channels=(rooms,))

    assert {
        method.name: [error.code for error in method.raises]
        for method in service.protocol.methods
    } == {"rooms.read": ["missing"], "rooms.update": ["missing", "locked"]}


def test_distinct_error_declarations_cannot_share_a_code_across_channels() -> None:
    rooms = RpcChannel(namespace="rooms")
    users = RpcChannel(namespace="users")

    @rooms.method(raises=[Error(KeyError, status=404, code="missing")])
    async def read_room() -> None: ...

    @users.method(raises=[Error(KeyError, status=404, code="missing")])
    async def read_user() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", channels=(rooms, users))

    with pytest.raises(
        ProtocolDefinitionError, match="Duplicate RPC error code: missing"
    ):
        service.freeze()


def test_close_when_events_complete_requires_events() -> None:
    service = RpcDefinition()
    service.socket(
        "/rpc",
        channels=(RpcChannel(namespace="plain"),),
        close_when_events_complete=True,
    )
    with pytest.raises(ProtocolDefinitionError, match="declare no events"):
        service.freeze()
