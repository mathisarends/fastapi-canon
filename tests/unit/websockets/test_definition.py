import pytest
from fastapi_canon import Error, WebSocketNamespace
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.websockets import Limits
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError


def test_endpoints_match_and_decode_their_path() -> None:
    endpoint = RpcDefinition().socket(
        "/items/{item_id}", namespaces=(WebSocketNamespace("items"),)
    )
    assert endpoint.match("/items/a%20b") == {"item_id": "a b"}
    assert endpoint.match("/items") is None


@pytest.mark.parametrize("path", ["rpc", "/rpc/", "/a//b", "/rpc?q=1", "/rpc#x"])
def test_invalid_paths(path: str) -> None:
    with pytest.raises(ProtocolDefinitionError):
        RpcDefinition().socket(path, namespaces=(WebSocketNamespace("channel"),))


def test_channel_cannot_be_mounted_twice() -> None:
    channel = WebSocketNamespace("control")
    service = RpcDefinition()
    service.socket("/one", namespaces=(channel,))
    with pytest.raises(ProtocolDefinitionError, match="only be mounted once"):
        service.socket("/two", namespaces=(channel,))


def test_endpoints_record_their_declared_context() -> None:
    class Session:
        pass

    service = RpcDefinition()
    session = service.socket(
        "/session", namespaces=(WebSocketNamespace("session"),), context=Session
    )
    plain = service.socket("/plain", namespaces=(WebSocketNamespace("plain"),))

    assert session.context is Session
    assert plain.context is None
    with pytest.raises(ProtocolDefinitionError, match="context must be a class"):
        service.socket(
            "/invalid",
            namespaces=(WebSocketNamespace("invalid"),),
            context="Session",  # type: ignore[arg-type]  # String context under test.
        )


def test_service_freezes_channels() -> None:
    channel = WebSocketNamespace("control")
    service = RpcDefinition()
    service.socket("/rpc", namespaces=(channel,))
    service.freeze()
    with pytest.raises(ProtocolDefinitionError, match="frozen"):
        service.socket("/other", namespaces=(WebSocketNamespace("other"),))


def test_endpoints_inherit_and_override_limits() -> None:
    default_limits = Limits(max_concurrency=4)
    endpoint_limits = Limits(max_concurrency=2)
    service = RpcDefinition(limits=default_limits)
    inherited = service.socket(
        "/one", namespaces=(WebSocketNamespace("one"),), name="one"
    )
    overridden = service.socket(
        "/two",
        namespaces=(WebSocketNamespace("two"),),
        name="two",
        limits=endpoint_limits,
    )

    assert inherited.limits is default_limits
    assert overridden.limits is endpoint_limits


def test_mounting_a_root_channel_includes_its_children() -> None:
    root = WebSocketNamespace("voice")
    turn = root.namespace("turn")

    @turn.method()
    async def start() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", namespaces=(root,))

    assert service.protocol.methods[0].name == "voice.turn.start"


def test_method_names_collide_across_channels() -> None:
    first = WebSocketNamespace("room")
    second = WebSocketNamespace("room")

    @first.method("play")
    async def play() -> None: ...

    @second.method("play")
    async def play_again() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", namespaces=(first, second))

    with pytest.raises(ProtocolDefinitionError, match="Duplicate RPC name"):
        service.freeze()


def test_overlapping_raises_preserve_per_method_errors() -> None:
    rooms = WebSocketNamespace("rooms")
    missing = Error(error=KeyError, status=404, code="missing")
    locked = Error(error=PermissionError, status=403, code="locked")

    @rooms.method(raises=[missing])
    async def read() -> None: ...

    @rooms.method(raises=[missing, locked])
    async def update() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", namespaces=(rooms,))

    assert {
        method.name: [error.code for error in method.raises]
        for method in service.protocol.methods
    } == {"rooms.read": ["missing"], "rooms.update": ["missing", "locked"]}


def test_distinct_error_declarations_cannot_share_a_code_across_channels() -> None:
    rooms = WebSocketNamespace("rooms")
    users = WebSocketNamespace("users")

    @rooms.method(raises=[Error(error=KeyError, status=404, code="missing")])
    async def read_room() -> None: ...

    @users.method(raises=[Error(error=KeyError, status=404, code="missing")])
    async def read_user() -> None: ...

    service = RpcDefinition()
    service.socket("/rpc", namespaces=(rooms, users))

    with pytest.raises(ErrorConfigurationError, match=r"conflicting .*missing"):
        service.freeze()
