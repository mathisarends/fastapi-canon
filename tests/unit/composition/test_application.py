from typing import assert_type

import pytest
from dishka import Provider, Scope
from dishka.exceptions import NoFactoryError

from fastapi_canon import Composition, Feature


class DescribeUseCase:
    async def __call__(self, feature: str, /, *, use_case: str) -> str:
        return f"{feature}.{use_case}"


async def test_run_preserves_the_use_case_signature() -> None:
    provider = Provider(scope=Scope.REQUEST)
    provider.provide(DescribeUseCase)
    composition = Composition(features=[Feature(name="catalog", providers=[provider])])

    result = await composition.run(DescribeUseCase, "users", use_case="seed")

    assert_type(result, str)
    assert result == "users.seed"


async def test_run_requires_a_registered_use_case() -> None:
    with pytest.raises(NoFactoryError):
        await Composition().run(DescribeUseCase, "users", use_case="seed")
