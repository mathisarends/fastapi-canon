import inspect
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Callable,
    Generator,
    Iterable,
    Iterator,
)
from types import UnionType
from typing import (
    Any,
    TypeAliasType,
    TypedDict,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from fastapi import APIRouter
from fastapi.datastructures import DefaultPlaceholder
from fastapi.routing import APIRoute
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import TypeAdapter

from fastapi_canon.errors import ConfigurationError

_ASYNC = (AsyncIterator, AsyncIterable, AsyncGenerator)
_SYNC = (Iterator, Iterable, Generator)


# smelt: ignore-next[pydantic/prefer-model] -- FastAPI route options
class _RouteIdentity(TypedDict, total=False):
    operation_id: str
    generate_unique_id_function: Callable[[APIRoute], str]


class StreamRouter(APIRouter):
    def stream[Endpoint: Callable[..., Any]](
        self,
        path: str,
        *,
        methods: list[str] | None = None,
        response_class: type[EventSourceResponse] = EventSourceResponse,
        # smelt: ignore-next[typing/implicit-keyword-contract] -- FastAPI route options
        **options: Any,
    ) -> Callable[[Endpoint], Endpoint]:
        selected = list(
            dict.fromkeys(
                method.upper()
                for method in (methods if methods is not None else ["GET"])
            )
        )
        if not selected or not set(selected) <= {"GET", "POST"}:
            raise ConfigurationError("Streams support GET and POST only")
        if "response_model" in options:
            raise TypeError("Streams infer their response model from the event type")
        for option, changes_contract in (
            (
                "response_model_include",
                options.get("response_model_include") is not None,
            ),
            ("response_model_exclude", bool(options.get("response_model_exclude"))),
            (
                "response_model_by_alias",
                options.get("response_model_by_alias", True) is not True,
            ),
            (
                "response_model_exclude_none",
                bool(options.get("response_model_exclude_none")),
            ),
            (
                "response_model_exclude_unset",
                bool(options.get("response_model_exclude_unset")),
            ),
            (
                "response_model_exclude_defaults",
                bool(options.get("response_model_exclude_defaults")),
            ),
        ):
            if changes_contract:
                raise TypeError(
                    f"{option} would change the stream's exported event contract"
                )
        status = options.get("status_code", 200)
        if status is not None and (not 200 <= status < 300 or status in (204, 205)):
            raise ConfigurationError(
                "A stream must use a successful status code with a body"
            )
        options.setdefault("response_description", "Stream of JSON events")

        def decorator(endpoint: Endpoint) -> Endpoint:
            validate_endpoint(endpoint)
            for method in selected:
                route_options = dict(options)
                if len(selected) > 1:
                    identity = self._route_identity(options, method.lower())
                    route_options.update(identity)
                self.api_route(
                    path,
                    methods=[method],
                    response_class=response_class,
                    **route_options,
                )(endpoint)
            return endpoint

        return decorator

    def _route_identity(self, options: dict[str, Any], suffix: str) -> _RouteIdentity:
        explicit = options.get("operation_id")
        if explicit is not None:
            return {"operation_id": f"{explicit}_{suffix}"}
        generate = options.get(
            "generate_unique_id_function", self.generate_unique_id_function
        )
        if isinstance(generate, DefaultPlaceholder):
            return {}

        def suffixed(route: APIRoute) -> str:
            return f"{generate(route)}_{suffix}"

        return {"generate_unique_id_function": suffixed}


def validate_endpoint(endpoint: Callable[..., Any]) -> Any:
    try:
        annotation = get_type_hints(endpoint, include_extras=True).get("return")
    except (NameError, TypeError) as exc:
        raise TypeError(
            f"Cannot resolve stream annotation for {endpoint.__name__}"
        ) from exc
    if inspect.isasyncgenfunction(endpoint):
        origins = _ASYNC
    elif inspect.isgeneratorfunction(endpoint):
        origins = _SYNC
    else:
        raise TypeError("A stream endpoint must be a generator function using yield")
    args = get_args(annotation)
    if get_origin(annotation) not in origins or not args:
        raise TypeError(
            "A stream must declare AsyncIterator[Event] (or Iterable[Event] for def)"
        )
    item = _payload_type(args[0])
    if _has_any(item) or item is ServerSentEvent:
        raise TypeError(
            "Declare a concrete JSON event type, not Any or ServerSentEvent"
        )
    adapter = TypeAdapter(item)
    try:
        adapter.json_schema(mode="serialization")
    except Exception as exc:
        raise TypeError(f"Unsupported stream item type: {item!r}") from exc
    return item


def _payload_type(item: Any) -> Any:
    if isinstance(item, TypeAliasType):
        payload = _payload_type(item.__value__)
        if payload is ServerSentEvent:
            return payload
        return item if payload is item.__value__ else payload
    if get_origin(item) in (UnionType, Union) and ServerSentEvent in get_args(item):
        payloads = (
            member for member in get_args(item) if member is not ServerSentEvent
        )
        item = next(payloads)
        for member in payloads:
            item = item | member
    return item


def _has_any(annotation: Any, seen: frozenset[int] = frozenset()) -> bool:
    if annotation is Any or any(
        annotation is item for item in (object, dict, list, tuple, set)
    ):
        return True
    if id(annotation) in seen:
        return False
    seen = seen | {id(annotation)}
    if isinstance(annotation, TypeAliasType):
        return _has_any(annotation.__value__, seen)
    return any(_has_any(arg, seen) for arg in get_args(annotation))
