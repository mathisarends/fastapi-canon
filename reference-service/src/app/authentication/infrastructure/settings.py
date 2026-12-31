from uuid import UUID

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AuthenticationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AUTHENTICATION_",
        env_file=("local.env", ".env"),
        extra="ignore",
    )

    local_bearer_token: SecretStr
    local_user_id: UUID

    def bearer_token(self) -> str:
        return self.local_bearer_token.get_secret_value()
