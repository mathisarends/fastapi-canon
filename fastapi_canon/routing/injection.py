from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from functools import cache
from typing import TYPE_CHECKING, Annotated, Any, TypeAliasType, get_args, get_origin

from fastapi import Depends
from starlette.requests import HTTPConnection


class Admission:
    def __init__(
        self, resolve: Callable[[type], Awaitable[Any]], stack: AsyncExitStack
    ) -> None:
        self._stack = stack
        self._resolve = resolve
        self.identities: dict[type, object] = {}

    async def resolve(self, dependency: type) -> Any:
        if dependency in self.identities:
            return self.identities[dependency]
        return await self._resolve(dependency)

    async def finish(self) -> None:
        await self._stack.aclose()


ADMISSION = "fastapi_canon.admission"


class _Injection:
    __slots__ = ()


_MARKER = _Injection()

if TYPE_CHECKING:
    type Inject[T] = Annotated[T, _MARKER]
else:

    class Inject:
        __slots__ = ()

        def __class_getitem__(cls, dependency: Any) -> Any:
            return _annotation(dependency)


def injected_dependency(annotation: Any) -> Any | None:
    while isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    if get_origin(annotation) is Annotated:
        dependency, *metadata = get_args(annotation)
        if _MARKER in metadata:
            return dependency
        return injected_dependency(dependency)
    return None


def injected_resolver_dependency(dependency: object) -> Any | None:
    return getattr(dependency, "__canon_injected_dependency__", None)


def injected_resolver(dependency: Any) -> Any:
    async def resolve(connection: HTTPConnection) -> Any:
        admission: Admission | None = connection.scope.get(ADMISSION)
        if admission is not None:
            return await admission.resolve(dependency)
        container = getattr(connection.state, "dishka_container", None)
        if container is None:
            raise RuntimeError(
                "Inject[...] and FromDishka[...] need a Dishka request container. "
                "Install the router with Composition(...).build(app), or call "
                "dishka.integrations.fastapi.setup_dishka(container, app)."
            )
        return await container.get(dependency)

    resolve.__name__ = resolve.__qualname__ = f"inject_{_name(dependency)}"
    resolve.__dict__["__canon_injected_dependency__"] = dependency
    return resolve


def _annotation(dependency: Any) -> Any:
    try:
        return _resolved_annotation(dependency)
    except TypeError:
        return _build_annotation(dependency)


@cache
def _resolved_annotation(dependency: Any) -> Any:
    return _build_annotation(dependency)


def _build_annotation(dependency: Any) -> Any:
    if isinstance(dependency, str):
        return (
            "__import__('fastapi_canon.routing.injection', fromlist=['Inject']).Inject"
            f"[{dependency}]"
        )
    return Annotated[dependency, _MARKER, Depends(injected_resolver(dependency))]


def _name(dependency: Any) -> str:
    return str(getattr(dependency, "__name__", "dependency"))
