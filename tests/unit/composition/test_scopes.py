from collections.abc import AsyncIterator
from typing import assert_type

import pytest
from dishka import Provider, Scope, make_async_container

from fastapi_canon import Scoped
from fastapi_canon.errors import ConfigurationError


class SyncUseCase:
    def __call__(self) -> int:
        return 1


class GeneratorUseCase:
    async def __call__(self) -> AsyncIterator[int]:
        yield 1


@pytest.mark.parametrize("service", [SyncUseCase, GeneratorUseCase])
async def test_scoped_opens_services_without_invoking_them(
    service: type[object],
) -> None:
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(service)
    async with make_async_container(provider) as container:
        scoped = Scoped(container, service)
        assert not callable(scoped)
        async with scoped.open() as first, scoped.open() as second:
            assert isinstance(first, service)
            assert first is not second


async def test_scoped_requires_app_container() -> None:
    class UseCase:
        async def __call__(self) -> int:
            return 1

    async with (
        make_async_container() as container,
        container(scope=Scope.REQUEST) as child,
    ):
        with pytest.raises(ConfigurationError, match="APP container"):
            Scoped(child, UseCase)


async def test_scoped_preserves_callable_signature() -> None:
    class UseCase:
        async def __call__(self, number: int, /, *, suffix: str) -> str:
            return f"{number}{suffix}"

    provider = Provider()
    provider.provide(UseCase, scope=Scope.REQUEST)
    async with make_async_container(provider) as container:
        scoped = Scoped(container, UseCase)
        async with scoped.open() as execute:
            assert_type(execute, UseCase)
            result = await execute(3, suffix="!")
            assert_type(result, str)
            assert result == "3!"


async def test_scoped_resolves_inherited_callable_from_named_component() -> None:
    class Base:
        async def __call__(self, value: str) -> str:
            return value.upper()

    class UseCase(Base):
        pass

    provider = Provider(component="named")
    provider.provide(UseCase, scope=Scope.REQUEST)
    async with make_async_container(provider) as container:
        scoped = Scoped(container, UseCase, component="named")
        async with scoped.open() as execute:
            assert await execute("canon") == "CANON"
