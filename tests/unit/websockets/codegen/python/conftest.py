from collections.abc import Iterator
from copy import deepcopy
from types import ModuleType

import pytest
from fastapi_canon.websockets.codegen import PythonClientOptions

from tests.fixtures.websocket_runtime import write_python_runtime
from tests.unit.websockets.codegen.helpers import imported_package


@pytest.fixture(scope="module")
def websocket_runtime(document, tmp_path_factory) -> Iterator[ModuleType]:
    root = tmp_path_factory.mktemp("websocket_runtime")
    package = "transport_runtime_client"
    deployed = deepcopy(document)
    deployed["servers"] = [
        {
            "name": "websocket",
            "url": "ws://test",
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        }
    ]
    write_python_runtime(
        deployed,
        root / package,
        PythonClientOptions(package=package),
    )
    with imported_package(root, package) as module:
        yield module
