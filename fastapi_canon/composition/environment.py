import sys
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from inspect import getattr_static

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope
from pydantic import AliasChoices, AliasPath, BaseModel, ValidationError
from pydantic.fields import FieldInfo

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.dishka import (
    dependency_binding,
    local_keys,
    registered_bindings,
)
from fastapi_canon.references import FieldRef


@dataclass(frozen=True, slots=True)
class EnvironmentField:
    attribute: str
    name: str
    field: FieldInfo
    aliases: tuple[str, ...]


def validate_settings(container: AsyncContainer) -> None:
    bindings = tuple(registered_bindings(container))
    registered = {binding.key.type_hint for binding in bindings}
    for key, scope, cached, aliased in bindings:
        if _is_settings(key):
            if scope is not Scope.APP or not cached:
                raise FeatureConfigurationError(
                    f"{key.type_hint.__name__} requires a cached APP provider"
                )
        elif not aliased and isinstance(key.type_hint, type):
            _reject_unvalidated(key.type_hint, registered)
    declared: dict[str, FieldInfo] = {}
    for key in settings_keys(container):
        for variable in environment_fields(key.type_hint):
            previous = declared.setdefault(variable.name, variable.field)
            if conflicting_fields(previous, variable.field):
                raise FeatureConfigurationError(
                    f"Conflicting settings declarations for {variable.name}"
                )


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


def _reject_unvalidated(model: type, registered: Collection[object]) -> None:
    name = model.__name__
    pydantic_settings = sys.modules.get("pydantic_settings")
    if pydantic_settings is not None and issubclass(
        model, pydantic_settings.BaseSettings
    ):
        raise FeatureConfigurationError(
            f"{name} reads the environment without Canon settings. "
            "Inherit from fastapi_canon.integrations.settings.Settings."
        )
    for settings in _settings_subclasses(model):
        if settings not in registered:
            raise FeatureConfigurationError(
                f"{name} is bound directly, but {settings.__name__} reads the "
                f"environment. Provide AnyOf[{settings.__name__}, {name}]."
            )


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
    for name, field in model.model_fields.items():
        aliases = _aliases(field) if config.get("validate_by_alias", True) else ()
        if aliases:
            variable = (prefix if target in ("alias", "all") else "") + aliases[0]
        else:
            variable = (prefix if target in ("variable", "all") else "") + name
        if not config.get("case_sensitive"):
            variable = variable.upper()
        yield EnvironmentField(name, variable, field, aliases)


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
