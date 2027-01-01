from collections.abc import Sequence

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration

from .feature import Feature, declared_feature, feature_for_test


def selected_feature_names(
    features: tuple[Feature, ...], requested: Sequence[Feature | str]
) -> set[str]:
    if not isinstance(requested, Sequence) or isinstance(requested, str):
        raise FeatureConfigurationError(
            "for_test features must be a sequence of features or names"
        )
    if not requested:
        raise FeatureConfigurationError("for_test expects at least one feature")
    known = {feature.name: feature for feature in features}
    selected: set[str] = set()
    for index, item in enumerate(requested):
        name = item.name if isinstance(item, Feature) else item
        if isinstance(item, Feature) and not _is_installed(item, known.get(name)):
            raise FeatureConfigurationError(
                "Select the exact Feature instances passed to Application"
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


def _is_installed(item: Feature, installed: Feature | None) -> bool:
    if installed is None:
        return False
    return item is installed or item is declared_feature(installed)


class ProjectFeature:
    def __init__(
        self, selected: set[str], enabled: frozenset[type[Integration]]
    ) -> None:
        self._selected = selected
        self._enabled = enabled

    def __call__(self, feature: Feature) -> Feature:
        return feature_for_test(
            feature, selected=feature.name in self._selected, enabled=self._enabled
        )
