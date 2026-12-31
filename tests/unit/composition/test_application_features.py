from dataclasses import replace

import pytest

from fastapi_canon import Application, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.logging import AccessLog


def test_application_snapshots_its_features() -> None:
    orders, health = Feature(name="orders"), Feature(name="health")
    declared = [orders, health]
    application = Application(features=declared)
    declared.clear()

    assert application.features == (orders, health)
    assert replace(application, integrations=(AccessLog(),)).features == (
        orders,
        health,
    )


def test_feature_names_are_unique() -> None:
    with pytest.raises(
        FeatureConfigurationError, match="feature name 'orders' is duplicated"
    ):
        Application(features=[Feature(name="orders"), Feature(name="orders")])


def test_for_test_rejects_repeated_and_foreign_features() -> None:
    application = Application(features=[Feature(name="orders")])
    with pytest.raises(FeatureConfigurationError, match="repeats feature 'orders'"):
        application.for_test(features=["orders", "orders"])
    with pytest.raises(FeatureConfigurationError, match="exact Feature"):
        application.for_test(features=[Feature(name="orders")])
