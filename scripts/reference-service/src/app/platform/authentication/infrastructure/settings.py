from uuid import UUID

from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict

from fastapi_canon.integrations.settings import Settings


class AuthenticationSettings(Settings):
    model_config = SettingsConfigDict(
        env_prefix="AUTHENTICATION_",
        env_file=("local.env", ".env"),
        extra="ignore",
    )

    local_bearer_token: SecretStr
    local_user_id: UUID

    def bearer_token(self) -> str:
        return self.local_bearer_token.get_secret_value()
