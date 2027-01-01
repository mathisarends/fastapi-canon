from typing import Any

import pytest
from fastapi import FastAPI

from fastapi_canon import Application, Feature, Service
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.logging import Logging


def test_identity_survives_feature_selection() -> None:
    composition = Application(
        name="api",
        version="2.1",
        environment="test",
        features=[Feature(name="orders")],
    )
    service = Service(name="api", version="2.1", environment="test")
    assert composition.service == service
    assert composition.for_test(features=["orders"]).service == service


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


def test_logging_requires_a_name() -> None:
    with pytest.raises(FeatureConfigurationError, match="requires name"):
        Application(integrations=[Logging()])


def test_reusing_an_app_requires_matching_services() -> None:
    app = Application(name="api").build(FastAPI())
    assert Application(name="api").build(app) is app
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        Application(name="worker").build(app)
