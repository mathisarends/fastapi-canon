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


def declared_features(
    values: Sequence[Feature | Bundle],
) -> tuple[Feature | Bundle, ...]:
    raw: object = values
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        raise FeatureConfigurationError(
            "features must be a sequence of Feature or Bundle objects"
        )
    declared: list[Feature | Bundle] = []
    items: Sequence[object] = values
    for index, value in enumerate(items):
        if not isinstance(value, (Feature, Bundle)):
            msg = f"features[{index}] must be a Feature or Bundle instance"
            raise FeatureConfigurationError(msg)
        declared.append(value)
    _validate_bundles(bundles_of(declared))
    return tuple(declared)


def bundles_of(declared: Sequence[Feature | Bundle]) -> tuple[Bundle, ...]:
    return tuple(item for item in declared if isinstance(item, Bundle))


def flatten_features(declared: Sequence[Feature | Bundle]) -> tuple[Feature, ...]:
    members: list[Feature] = []
    for item in declared:
        match item:
            case Bundle():
                members.extend(item.features)
            case Feature():
                members.append(item)
    result = unique_instances(members, Feature, "features")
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
    def __init__(self, selected: set[str], enabled: set[type[Integration]]) -> None:
        self._selected = selected
        self._enabled = enabled

    def __call__(self, item: Feature | Bundle) -> Feature | Bundle:
        match item:
            case Bundle():
                members = tuple(map(self._feature, item.features))
                if all(
                    left is right
                    for left, right in zip(members, item.features, strict=True)
                ):
                    return item
                return Bundle(name=item.name, features=members)
            case Feature():
                return self._feature(item)

    def _feature(self, feature: Feature) -> Feature:
        return feature_for_test(
            feature, selected=feature.name in self._selected, enabled=self._enabled
        )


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


def _validate_bundles(bundles: tuple[Bundle, ...]) -> None:
    unique_instances(bundles, Bundle, "bundles")
    names: set[str] = set()
    for bundle in bundles:
        if bundle.name in names:
            raise FeatureConfigurationError(
                f"bundle name {bundle.name!r} is duplicated"
            )
        names.add(bundle.name)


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
