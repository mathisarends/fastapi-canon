from types import MappingProxyType

from fastapi_canon.websockets.connection import (
    CLOSE_BY_CODE,
    REJECTION_CLOSES,
    RpcConnectionClose,
)

CLOSE_CODES = MappingProxyType(
    {close: code for code, close in CLOSE_BY_CODE.items()}
    | {RpcConnectionClose.OTHER: 1008}
)
_REJECTION_CLOSE_CODES = {
    rejection: CLOSE_CODES[close] for rejection, close in REJECTION_CLOSES.items()
}
REJECTION_CLOSE_CODES = MappingProxyType(_REJECTION_CLOSE_CODES)
MAX_CLOSE_REASON_BYTES = 123


def close_reason(reason: str) -> str:
    return reason.encode("utf-8")[:MAX_CLOSE_REASON_BYTES].decode(
        "utf-8", errors="ignore"
    )
