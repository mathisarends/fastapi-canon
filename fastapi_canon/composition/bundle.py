from collections.abc import Sequence
from dataclasses import dataclass

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Integration

from .feature import (
    Feature,
    feature_for_test,
    unique_instances,
    validate_unique_feature_names,
)


@dataclass(frozen=True, slots=True, init=False, eq=False)
class Bundle:
    name: str
    features: tuple[Feature, ...]

    def __init__(self, *, name: str, features: Sequence[Feature]) -> None:
        _validate_bundle_name(name)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "features", _bundle_features(name, features))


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


def flatten_features(
    bundles: Sequence[Bundle], features: Sequence[Feature]
) -> tuple[Feature, ...]:
    members: list[Feature] = []
    for bundle in bundles:
        members.extend(bundle.features)
    result = unique_instances((*members, *features), Feature, "features")
    validate_unique_feature_names(result)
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
        bundle = _selected_bundle(installed, item)
        if bundle in selected:
            raise FeatureConfigurationError(f"Repeated bundle {bundle.name!r}")
        selected.add(bundle)
    return selected


def selected_feature_names(
    features: tuple[Feature, ...],
    bundles: set[Bundle],
    requested: Sequence[Feature | str],
) -> set[str]:
    if not isinstance(requested, Sequence) or isinstance(requested, str):
        raise FeatureConfigurationError(
            "for_test features must be a sequence of features or names"
        )
    if not requested and not bundles:
        raise FeatureConfigurationError(
            "for_test expects at least one feature or bundle"
        )
    known = {feature.name: feature for feature in features}
    selected: set[str] = set()
    for bundle in bundles:
        selected.update(feature.name for feature in bundle.features)
    for index, item in enumerate(requested):
        name = item.name if isinstance(item, Feature) else item
        if isinstance(item, Feature) and known.get(name) is not item:
            raise FeatureConfigurationError(
                "Select the exact Feature instances passed to Composition"
            )
        if name not in known:
            available = ", ".join(repr(key) for key in known)
            msg = (
                f"for_test features[{index}] names unknown feature {name!r}; "
                f"available: {available or 'none'}"
            )
            raise FeatureConfigurationError(msg)
        if name in selected:
            msg = f"for_test features[{index}] repeats feature {name!r}"
            raise FeatureConfigurationError(msg)
        selected.add(name)
    return selected


class ProjectSelection:
    def __init__(
        self, selected: set[str], enabled: frozenset[type[Integration]]
    ) -> None:
        self._selected = selected
        self._enabled = enabled

    def feature(self, feature: Feature) -> Feature:
        return feature_for_test(
            feature, selected=feature.name in self._selected, enabled=self._enabled
        )

    def bundle(self, bundle: Bundle) -> Bundle:
        members = tuple(map(self.feature, bundle.features))
        if all(
            left is right for left, right in zip(members, bundle.features, strict=True)
        ):
            return bundle
        return Bundle(name=bundle.name, features=members)


def _selected_bundle(installed: Sequence[Bundle], item: Bundle | str) -> Bundle:
    match item:
        case str():
            matches = {bundle for bundle in installed if bundle.name == item}
            if len(matches) > 1:
                raise FeatureConfigurationError(f"Ambiguous bundle name {item!r}")
            if not matches:
                raise FeatureConfigurationError(f"Unknown bundle {item!r}")
            return matches.pop()
        case Bundle() if item in installed:
            return item
        case _:
            raise FeatureConfigurationError(
                "Select the exact Bundle instances passed to Composition"
            )


def _validate_bundle_name(name: object) -> None:
    if not isinstance(name, str) or not name.strip() or "\n" in name or "\r" in name:
        raise FeatureConfigurationError(
            "bundle name must be a non-empty, single-line string"
        )


def _bundle_features(name: str, features: Sequence[Feature]) -> tuple[Feature, ...]:
    if not isinstance(features, Sequence) or not features:
        raise FeatureConfigurationError(f"bundle {name!r} needs features")
    members = unique_instances(features, Feature, f"bundle {name!r} features")
    validate_unique_feature_names(members)
    return members
