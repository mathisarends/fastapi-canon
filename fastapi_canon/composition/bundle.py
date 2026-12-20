from collections.abc import Sequence
from dataclasses import dataclass

from fastapi_canon.composition.feature import (
    Feature,
    unique_instances,
    validate_unique_feature_names,
)
from fastapi_canon.errors import FeatureConfigurationError


@dataclass(frozen=True, slots=True, init=False, eq=False)
class Bundle:
    name: str
    features: tuple[Feature, ...]

    def __init__(self, *, name: str, features: Sequence[Feature]) -> None:
        if (
            not isinstance(name, str)
            or not name.strip()
            or "\n" in name
            or "\r" in name
        ):
            raise FeatureConfigurationError(
                "bundle name must be a non-empty, single-line string"
            )
        if not isinstance(features, Sequence) or not features:
            raise FeatureConfigurationError(f"bundle {name!r} needs features")
        members = unique_instances(features, Feature, f"bundle {name!r} features")
        validate_unique_feature_names(members)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "features", members)


def normalize_bundles(bundles: Sequence[Bundle]) -> tuple[Bundle, ...]:
    raw: object = bundles
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        raise FeatureConfigurationError("bundles must be a sequence of Bundle objects")
    result = unique_instances(bundles, Bundle, "bundles")
    names: set[str] = set()
    for bundle in result:
        if bundle.name in names:
            raise FeatureConfigurationError(
                f"bundle name {bundle.name!r} is duplicated"
            )
        names.add(bundle.name)
    return result


def select_bundles(
    installed: Sequence[Bundle], requested: Sequence[Bundle | str]
) -> set[Bundle]:
    if not isinstance(requested, Sequence) or isinstance(requested, str):
        raise FeatureConfigurationError(
            "Select bundles with a sequence of objects or names"
        )
    selected: set[Bundle] = set()
    for item in requested:
        if isinstance(item, str):
            matches = {bundle for bundle in installed if bundle.name == item}
            if len(matches) > 1:
                raise FeatureConfigurationError(f"Ambiguous bundle name {item!r}")
            if not matches:
                raise FeatureConfigurationError(f"Unknown bundle {item!r}")
            bundle = matches.pop()
        elif isinstance(item, Bundle) and item in installed:
            bundle = item
        else:
            raise FeatureConfigurationError(
                "Select the exact Bundle instances passed to Composition"
            )
        if bundle in selected:
            raise FeatureConfigurationError(f"Repeated bundle {bundle.name!r}")
        selected.add(bundle)
    return selected
