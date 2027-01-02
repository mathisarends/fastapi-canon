import sys
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from inspect import getattr_static
from pathlib import Path

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope
from pydantic import AliasChoices, AliasPath, BaseModel, ValidationError
from pydantic.fields import FieldInfo

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import IntegrationError
from fastapi_canon.integrations.dishka import (
    dependency_binding,
    local_keys,
    registered_bindings,
)
from fastapi_canon.references import FieldRef

from .provider_code import uses_type


@dataclass(frozen=True, slots=True)
class EnvironmentField:
    attribute: str
    name: str
    field: FieldInfo
    aliases: tuple[str, ...]
    decoding_enabled: bool


@dataclass(frozen=True, slots=True)
class _Declaration:
    model: type[BaseModel]
    variable: EnvironmentField

    @property
    def label(self) -> str:
        return f"{self.model.__name__}.{self.variable.attribute}"


def validate_settings(container: AsyncContainer) -> None:
    bindings = tuple(registered_bindings(container))
    registered = {binding.key.type_hint for binding in bindings}
    for binding in bindings:
        model = binding.key.type_hint
        if _is_settings(binding.key):
            outermost = binding.key.depth == 0
            if outermost and (binding.scope is not Scope.APP or not binding.cached):
                raise FeatureConfigurationError(
                    f"{model.__name__} requires a cached APP provider"
                )
        elif not binding.aliased and isinstance(model, type):
            _reject_unvalidated(model, binding.source, registered)
    declared: dict[str, _Declaration] = {}
    for key in settings_keys(container):
        for variable in environment_fields(key.type_hint):
            declaration = _Declaration(key.type_hint, variable)
            previous = declared.setdefault(variable.name, declaration)
            if conflicting_fields(previous.variable.field, variable.field):
                raise _conflict(previous, declaration)


def validate_references(
    container: AsyncContainer | None, references: Iterable[FieldRef]
) -> None:
    for field in references:
        root = DependencyKey(field.model, DEFAULT_COMPONENT)
        pending = [root]
        seen: set[DependencyKey] = set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            binding = dependency_binding(container, key, Scope.APP)
            if binding is None or binding.scope is not Scope.APP:
                raise FeatureConfigurationError(
                    f"{field.label} requires an APP provider"
                )
            if (
                key == root and not binding.cached
            ) or binding.requires_async_or_cleanup:
                raise FeatureConfigurationError(
                    f"{field.label} requires a cached synchronous APP provider "
                    "without managed resources"
                )
            pending.extend(binding.dependencies)


def read_setting(container: AsyncContainer | None, field: FieldRef) -> object:
    if container is None:
        raise FeatureConfigurationError(f"{field.label} requires an APP provider")
    try:
        settings = container.get_sync(field.model)
    except Exception as error:  # noqa: BLE001 -- provider errors can contain secrets
        raise FeatureConfigurationError(_failure(field.model, error)) from None
    try:
        return getattr(settings, field.name)
    except AttributeError:
        raise FeatureConfigurationError(f"{field.label} is missing") from None


async def resolve_settings(
    container: AsyncContainer, keys: Iterable[DependencyKey]
) -> None:
    failures: list[str] = []
    for key in keys:
        model = key.type_hint
        try:
            settings = await container.get(model, component=key.component)
        except Exception as error:  # noqa: BLE001 -- provider errors can contain secrets
            failures.append(_failure(model, error))
            continue
        if not isinstance(settings, model):
            failures.append(f"Settings provider must return {model.__name__}")
    if failures:
        raise FeatureConfigurationError("\n".join(dict.fromkeys(failures)))


def _failure(model: type, error: Exception) -> str:
    if isinstance(error, ValidationError) and issubclass(model, BaseModel):
        return f"Invalid settings for {model.__name__}{_invalid_fields(model, error)}"
    return f"Cannot resolve {model.__name__} ({type(error).__name__})"


def _is_settings(key: DependencyKey) -> bool:
    model = key.type_hint
    return (
        isinstance(model, type)
        and issubclass(model, BaseModel)
        and getattr_static(model, "__canon_settings__", None) is True
    )


def _reject_unvalidated(
    model: type, source: object, registered: Collection[object]
) -> None:
    name = model.__name__
    pydantic_settings = sys.modules.get("pydantic_settings")
    if pydantic_settings is not None and issubclass(
        model, pydantic_settings.BaseSettings
    ):
        raise IntegrationError(
            "canon.providers.E001",
            f"{name} reads the environment without Canon settings.",
            _settings_repair(model),
        )
    for settings in _settings_subclasses(model):
        if settings not in registered and uses_type(source, settings):
            raise IntegrationError(
                "canon.providers.E001",
                f"{name} is bound directly, but its provider uses "
                f"{settings.__name__}, which reads the environment.",
                f"Provide AnyOf[{settings.__name__}, {name}]. For fixed values, "
                f"bind {name} in a provider that does not use {settings.__name__}.",
            )


def _settings_repair(model: type) -> str:
    location = getattr(sys.modules.get(model.__module__), "__file__", None) or ""
    if {"site-packages", "dist-packages"}.isdisjoint(Path(location).parts):
        return "Inherit from fastapi_canon.integrations.settings.Settings."
    name = model.__name__
    return (
        f"Declare class Environment{name}(Settings, {name}) with Settings from "
        "fastapi_canon.integrations.settings and provide "
        f"AnyOf[Environment{name}, {name}]."
    )


def _conflict(first: _Declaration, second: _Declaration) -> IntegrationError:
    shape, other = _shape(first.variable.field), _shape(second.variable.field)
    if shape == other:
        difference = f"{first.label} and {second.label} have different defaults"
    else:
        difference = f"{first.label} is {shape} but {second.label} is {other}"
    return IntegrationError(
        "canon.providers.E001",
        f"Conflicting settings declarations for {first.variable.name}: {difference}.",
        "Declare both fields alike. Declare an inherited field again in the "
        "subclass and keep its alias.",
    )


def _shape(field: FieldInfo) -> str:
    annotation = field.annotation
    name = annotation.__name__ if isinstance(annotation, type) else str(annotation)
    return f"{'required' if field.is_required() else 'optional'} ({name})"


def _settings_subclasses(model: type) -> Iterator[type]:
    children: list[type] = type.__subclasses__(model)
    for child in children:
        if getattr_static(child, "__canon_settings__", None) is True:
            yield child
        yield from _settings_subclasses(child)


def settings_keys(container: AsyncContainer) -> Iterator[DependencyKey]:
    return filter(_is_settings, local_keys(container))


def environment_fields(model: type[BaseModel]) -> Iterator[EnvironmentField]:
    config: Mapping[str, object] = model.model_config
    target = config.get("env_prefix_target", "variable")
    prefix = str(config.get("env_prefix", ""))
    decoding_enabled = config.get("enable_decoding") is not False
    for name, field in model.model_fields.items():
        aliases = _aliases(field) if config.get("validate_by_alias", True) else ()
        if aliases:
            variable = (prefix if target in ("alias", "all") else "") + aliases[0]
        else:
            variable = (prefix if target in ("variable", "all") else "") + name
        if not config.get("case_sensitive"):
            variable = variable.upper()
        yield EnvironmentField(name, variable, field, aliases, decoding_enabled)


def _aliases(field: FieldInfo) -> tuple[str, ...]:
    match field.validation_alias:
        case AliasChoices() as choices:
            return tuple(str(path[0]) for path in choices.convert_to_aliases())
        case AliasPath() as alias:
            return (str(alias.path[0]),)
        case str() as name:
            return (name,)
        case None:
            return ()


def conflicting_fields(first: FieldInfo, second: FieldInfo) -> bool:
    if first is second:
        return False
    if (
        first.annotation != second.annotation
        or first.is_required() != second.is_required()
    ):
        return True
    if first.default_factory is not second.default_factory:
        return True
    if type(first.default) is not type(second.default):
        return True
    return (
        isinstance(first.default, (str, int, float)) and first.default != second.default
    )


def _invalid_fields(model: type[BaseModel], error: ValidationError) -> str:
    names: dict[object, str] = {}
    validated: tuple[str, ...] = ()
    if error.title == (model.model_config.get("title") or model.__name__):
        for variable in environment_fields(model):
            names[variable.attribute] = variable.name
            names.update(dict.fromkeys(variable.aliases, variable.name))
    else:
        validated = (error.title,)
    lines: list[str] = []
    for issue in error.errors(
        include_url=False, include_context=False, include_input=False
    ):
        key = issue["loc"][0] if issue["loc"] else None
        path = (*validated, names.get(key, key)) if isinstance(key, str) else validated
        where = f"{'.'.join(path)}: " if path else ""
        lines.append(f"\n  {where}{issue['type']}")
    return "".join(lines)
