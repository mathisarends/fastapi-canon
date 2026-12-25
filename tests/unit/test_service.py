from typing import Any

import pytest
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Service
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import Logging


def test_string_service_survives_feature_selection() -> None:
    composition = Composition(service="api", features=[Feature(name="orders")])
    assert composition.for_test(features=["orders"]).service == Service(name="api")


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"name": " "}, id="blank-name"),
        pytest.param({"name": None}, id="missing-name"),
        pytest.param({"version": ""}, id="blank-version"),
        pytest.param({"environment": 2}, id="invalid-environment"),
    ],
)
def test_invalid_service_fields(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError, match="service"):
        Service(**{"name": "api", **options})


def test_logging_requires_a_service() -> None:
    with pytest.raises(FeatureConfigurationError, match="service"):
        Composition(logging=Logging())


def test_reusing_an_app_requires_matching_services() -> None:
    app = Composition(service="api").build(FastAPI())
    assert Composition(service=Service(name="api")).build(app) is app
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        Composition(service="worker").build(app)
