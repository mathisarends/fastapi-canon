from typing import Any, cast

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope
from dishka.entities.factory_type import FactoryType
from fastapi import FastAPI
from pydantic import JsonValue

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import dependency_factory
from fastapi_canon.routing.credentials import credential_name
from fastapi_canon.routing.references import FieldRef

type References = tuple[tuple[str, FieldRef], ...]


def validate_credentials(
    container: AsyncContainer | None, references: References
) -> None:
    for _, field in references:
        root = DependencyKey(field.model, DEFAULT_COMPONENT)
        pending = [root]
        seen: set[DependencyKey] = set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            factory = dependency_factory(container, key, Scope.APP)
            if factory is None or factory.scope is not Scope.APP:
                raise FeatureConfigurationError(
                    f"{field.label} requires an APP provider"
                )
            if (key == root and not factory.cache) or factory.type in (
                FactoryType.ASYNC_FACTORY,
                FactoryType.ASYNC_GENERATOR,
                FactoryType.GENERATOR,
            ):
                raise FeatureConfigurationError(
                    f"{field.label} requires a cached synchronous APP provider "
                    "without managed resources"
                )
            pending.extend(factory.dependencies)
            pending.extend(factory.kw_dependencies.values())


def _resolve(container: AsyncContainer, field: FieldRef) -> str:
    try:
        settings = container.get_sync(field.model)
        value = getattr(settings, field.name)
    except Exception:  # noqa: BLE001 -- provider errors may include secret settings
        raise FeatureConfigurationError(
            f"Cannot resolve {field.label} for authentication"
        ) from None
    return credential_name(value, field.label)


def bind_credentials(
    app: FastAPI, container: AsyncContainer | None, references: References
) -> None:
    if not references:
        return
    assert container is not None
    names = {scheme: _resolve(container, field) for scheme, field in references}
    app.state.canon_credential_names = names
    previous = app.openapi

    def openapi() -> dict[str, JsonValue]:
        document = previous()
        schemes = document.get("components", {}).get("securitySchemes", {})
        for scheme, name in names.items():
            if scheme in schemes:
                schemes[scheme]["name"] = name
        return document

    cast(Any, app).openapi = openapi
