from __future__ import annotations

from typing import Unpack

from fastapi_canon.integration import WebSocketSettings
from fastapi_canon.websocket_kwargs import ConnectionKwargs

from .errors import ProtocolDefinitionError
from .groups import OperationGroup, endpoint_path_variables
from .options import check_option_names, checked_version


class WebSocket(WebSocketSettings):
    def __init__(
        self,
        path: str = "/ws",
        *,
        name: str | None = None,
        summary: str | None = None,
        subprotocol: str | None = None,
        session: bool = False,
        **options: Unpack[ConnectionKwargs],
    ) -> None:
        _validate_socket(path, options)
        if not isinstance(session, bool):
            raise ProtocolDefinitionError("WebSocket session must be a bool")
        self._path = path
        self.name = name
        self.summary = summary
        self.subprotocol = subprotocol
        self.session = session
        self.raises = OperationGroup(raises=options.get("raises", ())).raises
        self.requires = options.get("requires", ())
        self.version = checked_version(options.get("version"))
        self.middleware = tuple(options.get("middleware", ()))
        self.limits = options.get("limits")

    @property
    def path(self) -> str:
        return self._path


def _validate_socket(path: str, options: ConnectionKwargs) -> None:
    if path != "":
        endpoint_path_variables(path)
    check_option_names(options, ConnectionKwargs.__optional_keys__)
