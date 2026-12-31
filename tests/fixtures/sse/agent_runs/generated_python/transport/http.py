from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partialmethod
from typing import Any, Literal, cast
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from .auth import AuthContext, AuthSession, ClientAuth
from .options import DEFAULT, UNSET, Response, Timeout, adapter, parameter
from .problem import ApiError, HttpError, ProtocolError, TransportError
from .registry import PROBLEMS
from .sse.runtime import DEFAULT_TIMEOUT


def _segment(value: object) -> str:
    text = _scalar(value)
    if value is None or text in {".", ".."}:
        raise ValueError("Invalid path parameter")
    return quote(text, safe="")


def _scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _representations(case: Any) -> dict[str, Any]:
    if case is None or case is Response:
        return {}
    if isinstance(case, dict):
        return cast(dict[str, Any], case)
    return {"application/json": case}


def _query(values: Mapping[str, object] | None) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for name, value in (values or {}).items():
        if isinstance(value, list):
            pairs.extend((name, _scalar(item)) for item in cast(list[object], value))
        elif value is not None:
            pairs.append((name, _scalar(value)))
    return pairs


def _is_file(value: Any) -> bool:
    match value:
        case bytes():
            return True
        case (str() | None, content, *_) if isinstance(value, tuple):
            return isinstance(content, bytes) or hasattr(content, "read")
        case _:
            return False


def _parts(form: Mapping[str, Any]) -> list[tuple[str, Any]]:
    parts: list[tuple[str, Any]] = []
    for name, value in form.items():
        single = isinstance(value, str) or _is_file(value)
        repeated = isinstance(value, Sequence) and not single
        for item in cast(Sequence[Any], value if repeated else (value,)):
            if _is_file(item):
                parts.append((name, item))
            elif item is not None:
                parts.append((name, (None, _scalar(parameter(Any, item)))))
    return parts


def _body(body: Any, body_type: Any, content_type: str) -> dict[str, Any]:
    media = content_type.partition(";")[0].strip().lower()
    if media == "multipart/form-data":
        return {"files": _parts(body)}
    if body_type is UNSET:
        return {"content": body}
    encoder = adapter(body_type)
    value = encoder.validate_python(body)
    if media == "application/x-www-form-urlencoded":
        return {
            "data": encoder.dump_python(
                value, mode="json", by_alias=True, exclude_unset=True
            )
        }
    return {"content": encoder.dump_json(value, by_alias=True, exclude_unset=True)}


class Http:
    def __init__(
        self,
        base_url: str,
        headers: Mapping[str, str] | None,
        client: httpx.AsyncClient | None,
        auth: ClientAuth | None,
        timeout_seconds: Timeout = DEFAULT,
        retry_attempts: int = 0,
    ) -> None:
        if type(retry_attempts) is not int or retry_attempts < 0:
            raise ValueError("retry_attempts must be a nonnegative integer")
        self._retry_attempts = retry_attempts
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.headers = httpx.Headers(headers)
        self.client = client if client is not None else httpx.AsyncClient()
        self.auth = AuthSession(auth)
        self._responses: set[httpx.Response] = set()
        self._owned = client is None
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True
        await self.auth.aclose()
        for response in tuple(self._responses):
            await response.aclose()
            self._responses.discard(response)
        if self._owned:
            await self.client.aclose()

    @asynccontextmanager
    async def open_stream(
        self,
        method: str,
        url: str,
        *,
        headers: httpx.Headers,
        transport: Literal["http", "sse"] = "http",
        retries: int = 0,
        **options: Any,
    ) -> AsyncGenerator[httpx.Response, None]:
        if transport == "sse" and options.get("timeout") is httpx.USE_CLIENT_DEFAULT:
            if self.timeout_seconds is not DEFAULT:
                options["timeout"] = self.timeout_seconds
            elif self._owned:
                options["timeout"] = DEFAULT_TIMEOUT
        context = AuthContext(transport, url)
        for attempt in range(2):
            credentials, version, denial = await self.auth.credentials(context)
            renewed = None
            request_headers = httpx.Headers(credentials)
            request_headers.update(headers)
            async with AsyncExitStack() as stack:
                while True:
                    try:
                        response = await stack.enter_async_context(
                            self.client.stream(
                                method, url, headers=request_headers, **options
                            )
                        )
                        break
                    except (
                        httpx.ConnectError,
                        httpx.ReadError,
                        httpx.WriteError,
                        httpx.ConnectTimeout,
                        httpx.ReadTimeout,
                        httpx.WriteTimeout,
                        httpx.RemoteProtocolError,
                    ) as exc:
                        if not retries:
                            raise
                        if isinstance(exc, httpx.RemoteProtocolError) and str(exc) != (
                            "Server disconnected without sending a response."
                        ):
                            raise
                        retries -= 1
                        await asyncio.sleep(0)
                        if self.auth.closed:
                            raise RuntimeError("The client is closed") from None
                if self.closed:
                    raise RuntimeError("The client is closed")
                denied = response.status_code == 401
                if (
                    denied
                    and not attempt
                    and denial is None
                    and self.auth.provider.on_credentials_expired is not None
                ):
                    # Other methods renew for later calls and keep their 401.
                    repeatable = method.upper() in ("GET", "HEAD")
                    # Release the connection before the provider may reuse this pool.
                    await response.aread()
                    try:
                        renewed = await self.auth.renew(context, version)
                    except ApiError as error:
                        if error.renewal != "rejected":
                            raise
                        denial = error
                    if renewed and repeatable:
                        continue
                self._responses.add(response)
                try:
                    yield response
                    return
                except ApiError as error:
                    if denied and denial is not None:
                        error.renewal = "rejected"
                        raise error from denial.__cause__
                    if renewed is not None:
                        error.renewal = "renewed" if renewed else "declined"
                    raise
                finally:
                    self._responses.discard(response)

    async def _request(
        self, method: str, path: str, *, responses: dict[int, Any], **kwargs: Any
    ) -> Any:
        async with self.stream(method, path, responses=responses, **kwargs) as response:
            case = responses[response.status_code]
            if case is None:
                return None
            await response.aread()
            if case is Response:
                return response
            media = _media(response)
            if media == "application/json" or media.endswith("+json"):
                try:
                    return adapter(_representations(case)[media]).validate_json(
                        response.content
                    )
                except ValidationError as exc:
                    raise ProtocolError(
                        "Invalid HTTP response body", status=response.status_code
                    ) from exc
            return response.text

    get = partialmethod(_request, "GET")
    head = partialmethod(_request, "HEAD")
    post = partialmethod(_request, "POST")
    put = partialmethod(_request, "PUT")
    patch = partialmethod(_request, "PATCH")
    delete = partialmethod(_request, "DELETE")
    options = partialmethod(_request, "OPTIONS")
    trace = partialmethod(_request, "TRACE")

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        path: str,
        *,
        responses: dict[int, Any],
        path_params: Mapping[str, object] | None = None,
        query: Mapping[str, object] | None = None,
        header_params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None,
        timeout_seconds: Timeout,
        idempotent: bool = False,
        body: Any = UNSET,
        body_type: Any = UNSET,
        content_type: str = "application/json",
    ) -> AsyncGenerator[httpx.Response, None]:
        if self.closed:
            raise RuntimeError("The client is closed")
        if path_params:
            path = re.sub(r"\{([^{}]+)\}", lambda m: _segment(path_params[m[1]]), path)
        request_headers = self.headers.copy()
        media = dict.fromkeys(
            name for case in responses.values() for name in _representations(case)
        )
        if media:
            request_headers["Accept"] = ", ".join(media)
        if headers:
            request_headers.update(headers)
        for name, value in (header_params or {}).items():
            if value is not None:
                request_headers[name] = _scalar(value)
        options: dict[str, Any] = {}
        if timeout_seconds is DEFAULT:
            timeout_seconds = self.timeout_seconds
        if timeout_seconds is not DEFAULT:
            options["timeout"] = timeout_seconds
        if body is not UNSET:
            options.update(_body(body, body_type, content_type))
            if "files" not in options:
                request_headers["Content-Type"] = content_type
        replayable = "files" not in options and isinstance(
            options.get("content", b""), (bytes, str)
        )
        yielded = False
        status: int | None = None
        try:
            async with self.open_stream(
                method,
                self.base_url + path,
                params=_query(query),
                headers=request_headers,
                follow_redirects=False,
                retries=self._retry_attempts if idempotent and replayable else 0,
                **options,
            ) as response:
                status = response.status_code
                if response.is_error:
                    await _failure(response)
                if status not in responses:
                    raise ProtocolError(
                        f"Undeclared HTTP status {status}", status=status
                    )
                declared = _representations(responses[status])
                if declared and (received := _media(response)) not in declared:
                    raise ProtocolError(
                        f"Unexpected HTTP response type {received!r}", status=status
                    )
                yielded = True
                yield response
        except httpx.DecodingError as exc:
            raise ProtocolError(
                "Invalid HTTP response encoding", status=status
            ) from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            if yielded and not isinstance(exc, httpx.TransportError):
                # Raised by the caller inside its download block.
                raise
            raise TransportError("HTTP request failed") from exc


def _media(response: httpx.Response) -> str:
    content_type: str = response.headers.get("content-type", "")
    return content_type.partition(";")[0].strip().lower()


async def _failure(response: httpx.Response) -> None:
    try:
        await response.aread()
    except (httpx.TransportError, httpx.DecodingError) as exc:
        raise HttpError(response, None) from exc
    try:
        details = response.json()
    except ValueError:
        details = response.text or None
    raise PROBLEMS.http(response, details)
