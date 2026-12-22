from dataclasses import replace

import pytest

from fastapi_canon import Bundle, Composition, Feature
from fastapi_canon.errors import FeatureConfigurationError


def test_composition_snapshots_bundles_and_features_in_declared_order() -> None:
    auth, users, orders, health = (
        Feature(name=name) for name in ("auth", "users", "orders", "health")
    )
    members = [auth, users]
    kernel = Bundle(name="kernel", features=members)
    sales = Bundle(name="sales", features=[orders])
    declared: list[Feature | Bundle] = [kernel, sales, health]
    composition = Composition(features=declared)
    members.clear()
    declared.clear()

    assert composition.features == (kernel, sales, health)
    assert composition.bundles == (kernel, sales)
    assert kernel.features == (auth, users)
    assert composition.all_features == (auth, users, orders, health)


def test_replacing_composition_keeps_bundles_without_reinstalling_their_features() -> (
    None
):
    orders = Feature(name="orders")
    sales = Bundle(name="sales", features=[orders])
    health = Feature(name="health")
    production = Composition(features=[sales, health])
    changed = replace(production, request_logging=True)
    assert changed.bundles == (sales,)
    assert changed.features == (sales, health)
    assert changed.all_features == (orders, health)


@pytest.mark.parametrize("name", ["", " ", "two\nlines"])
def test_invalid_bundle_names(name: str) -> None:
    with pytest.raises(FeatureConfigurationError, match="bundle name"):
        Bundle(name=name, features=[Feature(name="orders")])


def test_a_bundle_needs_features() -> None:
    with pytest.raises(FeatureConfigurationError, match="needs features"):
        Bundle(name="sales", features=[])


def test_features_reject_other_objects() -> None:
    with pytest.raises(FeatureConfigurationError, match=r"features\[1\].*Bundle"):
        Composition(features=[Feature(name="orders"), object()])  # type: ignore[list-item]  # Invalid member under test.


def test_a_bundle_cannot_nest_another_bundle() -> None:
    sales = Bundle(name="sales", features=[Feature(name="orders")])
    with pytest.raises(FeatureConfigurationError, match="Feature instance"):
        Bundle(name="all", features=[sales])  # type: ignore[list-item]  # Invalid member under test.


def test_bundle_names_must_be_unique() -> None:
    orders = Bundle(name="sales", features=[Feature(name="orders")])
    prices = Bundle(name="sales", features=[Feature(name="prices")])
    with pytest.raises(
        FeatureConfigurationError, match="bundle name 'sales' is duplicated"
    ):
        Composition(features=[orders, prices])


def test_feature_names_are_global_across_bundles_and_standalone_features() -> None:
    sales = Bundle(name="sales", features=[Feature(name="orders")])
    with pytest.raises(
        FeatureConfigurationError, match="feature name 'orders' is duplicated"
    ):
        Composition(features=[sales, Feature(name="orders")])


def test_a_feature_object_cannot_belong_to_two_bundles() -> None:
    orders = Feature(name="orders")
    sales = Bundle(name="sales", features=[orders])
    shipping = Bundle(name="shipping", features=[orders])
    with pytest.raises(
        FeatureConfigurationError, match="duplicates an earlier instance"
    ):
        Composition(features=[sales, shipping])


def test_for_test_rejects_repeated_members_and_uninstalled_bundles() -> None:
    sales = Bundle(name="sales", features=[Feature(name="orders")])
    composition = Composition(features=[sales])
    with pytest.raises(FeatureConfigurationError, match="repeats feature 'orders'"):
        composition.for_test(bundles=[sales], features=["orders"])
    with pytest.raises(FeatureConfigurationError, match="Repeated bundle"):
        composition.for_test(bundles=[sales, "sales"])
    foreign = Bundle(name="sales", features=sales.features)
    with pytest.raises(FeatureConfigurationError, match="exact Bundle"):
        composition.for_test(bundles=[foreign])
    with pytest.raises(FeatureConfigurationError, match="exact Feature"):
        composition.for_test(features=[Feature(name="orders")])
