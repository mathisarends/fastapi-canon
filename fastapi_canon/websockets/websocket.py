from types import MappingProxyType

from .connection import (
    CLOSE_BY_CODE,
    RpcConnectionClose,
)

CLOSE_CODES = MappingProxyType(
    {close: code for code, close in CLOSE_BY_CODE.items()}
    | {RpcConnectionClose.OTHER: 1008}
)
MAX_CLOSE_REASON_BYTES = 123


def close_reason(reason: str) -> str:
    return reason.encode("utf-8")[:MAX_CLOSE_REASON_BYTES].decode(
        "utf-8", errors="ignore"
    )
