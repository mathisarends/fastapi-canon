from dataclasses import replace

import pytest

from fastapi_canon.websockets import Connection
from fastapi_canon.websockets.connection import Handshake
from fastapi_canon.websockets.testing import InMemorySocket


@pytest.mark.parametrize("path_params", [None, {}])
def test_explicit_empty_path_parameters_override_the_handshake(
    path_params: dict[str, str] | None,
) -> None:
    class Socket(InMemorySocket):
        @property
        def handshake(self) -> Handshake:
            return replace(super().handshake, path_params={"room": "one"})

    connection = Connection.create("room", Socket("/rooms/one"), path_params)

    assert connection.path_params == ({"room": "one"} if path_params is None else {})
