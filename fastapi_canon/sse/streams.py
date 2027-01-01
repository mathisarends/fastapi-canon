import inspect
import logging
from collections.abc import (
    AsyncGenerator,
    AsyncIterable,
    AsyncIterator,
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AsyncExitStack, aclosing
from functools import wraps
from types import UnionType
from typing import (
    Annotated,
    Any,
    TypeAliasType,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import TypeAdapter
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.routing import Match

from fastapi_canon.error.catalog import app_registry, internal_problem, problem_for
from fastapi_canon.error.openapi import inherited_contract
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ConfigurationError, ResponseConfigurationError
from fastapi_canon.routing import (
    NativeAPIRouteKwargs,
    Resumable,
    Resume,
    injected_dependency,
    resume_parameter,
)
from fastapi_canon.traversal import iter_contract_routes

from .events import Event, read_resume

logger = logging.getLogger(__name__)

_MODEL_FILTERS = (
    "response_model_exclude",
    "response_model_exclude_none",
    "response_model_exclude_unset",
    "response_model_exclude_defaults",
)
_ASYNC = (AsyncIterator, AsyncIterable, AsyncGenerator)
_SYNC = (Iterator, Iterable, Generator)


def stream_operations(
    options: NativeAPIRouteKwargs,
    errors: Sequence[AnyError],
    *,
    generate_id: Callable[[APIRoute], str],
) -> tuple[NativeAPIRouteKwargs, ...]:
    _check_options(options)
    extra = dict(options.get("openapi_extra") or {})
    if "x-canon-stream" in extra:
        raise ConfigurationError("x-canon-stream is reserved for Canon")
    extra["x-canon-stream"] = {
        "version": 1,
        "errorIds": [str(id(error)) for error in errors],
    }
    shared: NativeAPIRouteKwargs = {
        "response_class": EventSourceResponse,
        "response_description": "Event stream of JSON events",
        **options,
        "openapi_extra": extra,
    }
    methods = _stream_methods(options.get("methods"))
    if len(methods) == 1:
        return ({**shared, "methods": methods},)
    return tuple(
        _method_operation(shared, method, generate_id=generate_id) for method in methods
    )


def stream_endpoint(  # noqa: C901, PLR0915 -- follows one stream from start to end
    endpoint: Callable[..., Any],
    registry: ErrorRegistry | None,
    errors: Sequence[AnyError],
) -> tuple[Callable[..., Any], str | None]:
    item_type, profile = _event_type(endpoint)
    hints = get_type_hints(endpoint, include_extras=True)
    adapter = TypeAdapter(item_type)
    signature = inspect.signature(endpoint)
    resume = resume_parameter(
        tuple(
            name
            for name in signature.parameters
            if injected_dependency(hints.get(name)) is Resume
        ),
        resumable=profile == "resume",
    )
    if resume is not None:
        hints[resume] = Annotated[Resume, Depends(read_resume)]
    request_hints = get_type_hints(endpoint)
    existing_request = next(
        (
            p.name
            for p in signature.parameters.values()
            if request_hints.get(p.name, p.annotation) is Request
        ),
        None,
    )
    request_name = existing_request or "_canon_request"
    if existing_request is None:
        while request_name in signature.parameters:
            request_name += "_"
    cleanup_name = "_canon_cleanup"
    while cleanup_name in signature.parameters:
        cleanup_name += "_"

    @wraps(endpoint)
    async def wrapped(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        request: Request = kwargs[request_name]
        if existing_request is None:
            kwargs.pop(request_name)
        cleanup: AsyncExitStack = kwargs.pop(cleanup_name)
        operation = request.scope["route"].unique_id
        catalog = app_registry(
            request.app, registry if registry is not None else ErrorRegistry(errors=[])
        )
        source = endpoint(*args, **kwargs)
        iterator = (
            source
            if inspect.isasyncgen(source)
            else cast(AsyncGenerator[Any, None], iterate_in_threadpool(source))
        )
        if inspect.isgenerator(source):
            cleanup.push_async_callback(run_in_threadpool, source.close)
        cleanup.push_async_callback(iterator.aclose)
        request.scope["_canon_stream_outcome"] = "aborted"
        try:
            async with aclosing(iterator):
                async for item in iterator:
                    yield _frame(item, adapter, profile=profile)
        except Exception as exc:  # pylint: disable=broad-exception-caught  # generator boundary
            declared = catalog.resolve(exc)
            effective_errors = (*errors, *_inherited_stream_errors(request))
            problem = None
            if declared is None:
                logger.error("SSE operation %s failed", operation, exc_info=exc)
            elif not any(declared is error for error in effective_errors):
                logger.error(
                    "SSE operation %s raised registered error %r missing from raises=. "
                    "Add its Error to raises= if clients should handle it.",
                    operation,
                    declared.code,
                    exc_info=exc,
                )
            else:
                try:
                    problem = problem_for(catalog, exc)
                except Exception:  # pylint: disable=broad-exception-caught  # application renderer
                    logger.exception("SSE problem renderer failed for %s", operation)
            if problem is None:
                problem = internal_problem(catalog)
            request.scope["_canon_stream_outcome"] = "error"
            request.scope["_canon_stream_code"] = problem.code
            yield ServerSentEvent(event="canon.problem", data=problem.as_dict())
            return
        finally:
            if inspect.isgenerator(source):
                source.close()
        request.scope["_canon_stream_outcome"] = "ok"
        yield ServerSentEvent(event="canon.complete", data={})

    parameters = [
        p.replace(annotation=hints.get(p.name, p.annotation))
        for p in signature.parameters.values()
    ]
    position = next(
        (
            i
            for i, p in enumerate(parameters)
            if p.kind == inspect.Parameter.VAR_KEYWORD
        ),
        len(parameters),
    )
    supplied: dict[str, Any] = {
        cleanup_name: Annotated[AsyncExitStack, Depends(stream_cleanup)]
    }
    if existing_request is None:
        supplied[request_name] = Request
    parameters[position:position] = [
        inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=annotation)
        for name, annotation in supplied.items()
    ]
    wrapped.__annotations__ = {
        **{
            p.name: p.annotation
            for p in parameters
            if p.annotation is not inspect.Parameter.empty
        },
        "return": AsyncIterator[item_type],
    }
    cast(Any, wrapped).__signature__ = signature.replace(
        parameters=parameters, return_annotation=AsyncIterator[item_type]
    )
    wrapped.__dict__["__canon_declared_endpoint__"] = getattr(
        endpoint, "__canon_declared_endpoint__", endpoint
    )
    return wrapped, profile


async def stream_cleanup() -> AsyncGenerator[AsyncExitStack]:
    async with AsyncExitStack() as stack:
        yield stack


def _frame(
    item: Any, adapter: TypeAdapter[Any], *, profile: str | None
) -> ServerSentEvent:
    if profile == "resume":
        if not isinstance(item, Resumable):
            raise ConfigurationError(
                "A Resumable[T] stream must yield Resumable instances"
            )
        entry = cast(Resumable[Any], item)
        frame, payload = ServerSentEvent(id=entry.cursor), entry.data
    elif isinstance(item, ServerSentEvent):
        if item.raw_data is not None or (
            item.comment is not None and item.data is None
        ):
            raise ConfigurationError(
                "Canon event streams require typed JSON business events"
            )
        frame, payload = item, item.data
    elif profile == "envelope":
        if not isinstance(item, Event):
            raise ConfigurationError("An Event[T] stream must yield Event instances")
        typed = cast(Event[Any], item)
        frame = ServerSentEvent(event=typed.event, id=typed.id)
        payload = typed.data
    else:
        frame, payload = ServerSentEvent(), item
    if frame.event and frame.event.startswith("canon."):
        raise ConfigurationError("canon.* SSE event names are reserved")
    value = adapter.validate_python(payload)
    raw = adapter.dump_json(value, by_alias=True).decode("utf-8")
    return frame.model_copy(update={"data": None, "raw_data": raw})


def _check_options(options: Mapping[str, object]) -> None:
    response_class = options.get("response_class", EventSourceResponse)
    if not isinstance(response_class, type) or not issubclass(
        response_class, EventSourceResponse
    ):
        raise ConfigurationError("SSE response_class must extend EventSourceResponse")
    if "idempotent" in options:
        raise ConfigurationError("idempotent is unavailable for event streams")
    if "response" in options:
        raise ResponseConfigurationError(
            "Event streams infer their event contract; remove response="
        )
    if "response_model" in options:
        raise ConfigurationError(
            "Omit response_model for event streams, which infer it from the event type"
        )
    changed = _changed_serialization(options)
    if changed is not None:
        raise ConfigurationError(
            f"{changed} would change the event stream's exported contract"
        )
    status = options.get("status_code")
    if status is not None and not _allows_body(status):
        raise ConfigurationError(
            "Event stream status_code must be a successful integer status with a body"
        )


def _allows_body(status: object) -> bool:
    if not isinstance(status, int) or status in (204, 205):
        return False
    return 200 <= status < 300


def _changed_serialization(options: Mapping[str, object]) -> str | None:
    if options.get("response_model_include") is not None:
        return "response_model_include"
    if options.get("response_model_by_alias", True) is not True:
        return "response_model_by_alias"
    return next((name for name in _MODEL_FILTERS if options.get(name)), None)


def _stream_methods(methods: object) -> list[str]:
    if methods is None:
        return ["GET"]
    message = "Event stream methods must be a sequence of GET and POST strings"
    if not isinstance(methods, Sequence) or not methods:
        raise ConfigurationError(message)
    selected: list[str] = []
    for method in cast(Sequence[object], methods):
        if not isinstance(method, str) or method.upper() not in {"GET", "POST"}:
            raise ConfigurationError(message)
        selected.append(method.upper())
    return list(dict.fromkeys(selected))


def _method_operation(
    options: NativeAPIRouteKwargs,
    method: str,
    *,
    generate_id: Callable[[APIRoute], str],
) -> NativeAPIRouteKwargs:
    operation: NativeAPIRouteKwargs = {**options, "methods": [method]}
    explicit = options.get("operation_id")
    if explicit is not None:
        operation["operation_id"] = f"{explicit}_{method.lower()}"
    else:
        operation["generate_unique_id_function"] = lambda route: (
            f"{generate_id(route)}_{method.lower()}"
        )
    return operation


def _event_type(endpoint: Callable[..., Any]) -> tuple[Any, str | None]:
    try:
        annotation = get_type_hints(endpoint, include_extras=True).get("return")
    except (NameError, TypeError) as exc:
        raise ConfigurationError(
            f"Cannot resolve event stream annotation for {endpoint.__name__}"
        ) from exc
    if inspect.isasyncgenfunction(endpoint):
        origins = _ASYNC
    elif inspect.isgeneratorfunction(endpoint):
        origins = _SYNC
    else:
        raise ConfigurationError(
            "An event stream endpoint must be a generator function using yield"
        )
    args = get_args(annotation)
    if get_origin(annotation) not in origins or not args:
        raise ConfigurationError(
            "An event stream must declare AsyncIterator[Event] "
            "(or Iterable[Event] for def)"
        )
    item = _payload_type(args[0])
    declared = _unwrapped(item)
    profile = {Event: "envelope", Resumable: "resume"}.get(get_origin(declared))
    if profile:
        (item,) = get_args(declared)
    if _has_any(item) or _unwrapped(item) is ServerSentEvent or _contains_event(item):
        raise ConfigurationError(
            "Declare a concrete JSON event type, not Any or ServerSentEvent"
        )
    try:
        adapter = TypeAdapter(item)
        adapter.json_schema(mode="serialization")
    except Exception as exc:
        raise ConfigurationError(
            f"Unsupported event stream item type: {item!r}"
        ) from exc
    return item, profile


def _contains_event(item: Any) -> bool:
    item = _unwrapped(item)
    if item in (Event, Resumable) or get_origin(item) in (Event, Resumable):
        return True
    return get_origin(item) in (Union, UnionType) and any(
        _contains_event(member) for member in get_args(item)
    )


def _payload_type(item: Any) -> Any:
    declared = _unwrapped(item)
    if get_origin(declared) in (UnionType, Union) and ServerSentEvent in get_args(
        declared
    ):
        payloads = (
            member for member in get_args(declared) if member is not ServerSentEvent
        )
        item = next(payloads)
        for member in payloads:
            item = item | member
    return item


def _unwrapped(item: Any) -> Any:
    if isinstance(item, TypeAliasType):
        return _unwrapped(item.__value__)
    origin = get_origin(item)
    if origin is Annotated:
        return _unwrapped(get_args(item)[0])
    if not isinstance(origin, TypeAliasType):
        return item
    value = origin.__value__
    bindings = dict(zip(origin.__type_params__, get_args(item), strict=False))
    if isinstance(value, TypeVar):
        value = bindings.get(value, value)
    elif parameters := getattr(value, "__parameters__", ()):
        value = value[tuple(bindings.get(param, param) for param in parameters)]
    return _unwrapped(value)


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


def _inherited_stream_errors(request: Request) -> tuple[AnyError, ...]:
    for _, route in iter_contract_routes(request.app.routes, include_mounts=False):
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return inherited_contract(route).router_errors
    return ()
