from dishka import AsyncContainer
from fastapi import FastAPI

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.references import FieldRef
from fastapi_canon.routing.credentials import credential_name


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
    app: FastAPI, container: AsyncContainer | None, references: tuple[FieldRef, ...]
) -> dict[FieldRef, str]:
    if not references:
        return {}
    assert container is not None
    names = {field: _resolve(container, field) for field in references}
    app.state.canon_credential_names = names
    return names
