import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Protocol


class ClientTransport(Protocol):
    """The connection the client speaks through."""

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        metadata: Mapping[str, str] | None = None,
    ) -> Any: ...

    def stream_messages(self) -> AsyncIterator[dict[str, Any]]: ...

    async def aclose(self) -> None: ...


def validate_stream_options(size: int, overflow: str) -> None:
    if type(size) is not int or size <= 0:
        raise ValueError("stream_queue_size must be a positive integer")
    if overflow not in ("drop_oldest", "error"):
        raise ValueError("stream_overflow must be 'error' or 'drop_oldest'")


async def buffer_full[T](queue: asyncio.Queue[T]) -> bool:
    """Let a ready consumer drain the queue before enforcing its limit."""
    if queue.full():
        await asyncio.sleep(0)
    return queue.full()


def can_drop_payload(message: object) -> bool:
    params = message.get("params") if isinstance(message, dict) else None
    return (
        isinstance(params, dict)
        and "payload" in params
        and "error" not in params
        and "complete" not in params
    )


def validate_request_metadata(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or any(
        key not in ("traceparent", "tracestate", "baggage") or not isinstance(item, str)
        for key, item in value.items()
    ):
        raise ValueError("Request meta must contain only supported string fields")
    result = dict(value)
    try:
        size = len(
            json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
        )
    except UnicodeEncodeError as error:
        raise ValueError("Request meta must contain valid Unicode") from error
    if size > 4096:
        raise ValueError("Request meta exceeds 4096 UTF-8 bytes")
    return result
