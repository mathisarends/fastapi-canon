import pytest

from fastapi_canon import Error
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.websockets import Limits
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.groups import OperationGroup


def test_endpoints_match_and_decode_their_path() -> None:
    endpoint = ServiceDefinition().socket(
        "/items/{item_id}", groups=(OperationGroup("items"),)
    )
    assert endpoint.match("/items/a%20b") == {"item_id": "a b"}
    assert endpoint.match("/items") is None


@pytest.mark.parametrize("path", ["websocket", "/ws/", "/a//b", "/ws?q=1", "/ws#x"])
def test_invalid_paths(path: str) -> None:
    with pytest.raises(ProtocolDefinitionError):
        ServiceDefinition().socket(path, groups=(OperationGroup("channel"),))


def test_channel_cannot_be_mounted_twice() -> None:
    channel = OperationGroup("control")
    service = ServiceDefinition()
    service.socket("/one", groups=(channel,))
    with pytest.raises(ProtocolDefinitionError, match="only be mounted once"):
        service.socket("/two", groups=(channel,))


def test_service_freezes_channels() -> None:
    channel = OperationGroup("control")
    service = ServiceDefinition()
    service.socket("/ws", groups=(channel,))
    service.freeze()
    with pytest.raises(ProtocolDefinitionError, match="frozen"):
        service.socket("/other", groups=(OperationGroup("other"),))


def test_endpoints_inherit_and_override_limits() -> None:
    default_limits = Limits(max_concurrency=4)
    endpoint_limits = Limits(max_concurrency=2)
    service = ServiceDefinition(limits=default_limits)
    inherited = service.socket("/one", groups=(OperationGroup("one"),), name="one")
    overridden = service.socket(
        "/two",
        groups=(OperationGroup("two"),),
        name="two",
        limits=endpoint_limits,
    )

    assert inherited.limits is default_limits
    assert overridden.limits is endpoint_limits


def test_mounting_a_root_channel_includes_its_children() -> None:
    root = OperationGroup("voice")
    turn = root.namespace("turn")

    @turn.method()
    async def start() -> None: ...

    service = ServiceDefinition()
    service.socket("/ws", groups=(root,))

    assert service.protocol.methods[0].name == "voice.turn.start"


def test_method_names_collide_across_channels() -> None:
    first = OperationGroup("room")
    second = OperationGroup("room")

    @first.method(name="play")
    async def play() -> None: ...

    @second.method(name="play")
    async def play_again() -> None: ...

    service = ServiceDefinition()
    service.socket("/ws", groups=(first, second))

    with pytest.raises(ProtocolDefinitionError, match="Duplicate WebSocket operation"):
        service.freeze()


def test_overlapping_raises_preserve_per_method_errors() -> None:
    rooms = OperationGroup("rooms")
    missing = Error(error=KeyError, status=404, code="missing")
    locked = Error(error=PermissionError, status=403, code="locked")

    @rooms.method(raises=[missing])
    async def read() -> None: ...

    @rooms.method(raises=[missing, locked])
    async def update() -> None: ...

    service = ServiceDefinition()
    service.socket("/ws", groups=(rooms,))

    assert {
        method.name: [error.code for error in method.raises]
        for method in service.protocol.methods
    } == {"rooms.read": ["missing"], "rooms.update": ["missing", "locked"]}


def test_distinct_error_declarations_cannot_share_a_code_across_channels() -> None:
    rooms = OperationGroup("rooms")
    users = OperationGroup("users")

    @rooms.method(raises=[Error(error=KeyError, status=404, code="missing")])
    async def read_room() -> None: ...

    @users.method(raises=[Error(error=KeyError, status=404, code="missing")])
    async def read_user() -> None: ...

    service = ServiceDefinition()
    service.socket("/ws", groups=(rooms, users))

    with pytest.raises(ErrorConfigurationError, match=r"conflicting .*missing"):
        service.freeze()
