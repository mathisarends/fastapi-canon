from hmac import compare_digest

from app.application import CurrentUser
from app.authentication.application import AuthenticationFailed, TokenVerifier
from app.authentication.infrastructure.settings import AuthenticationSettings


class LocalTokenVerifier(TokenVerifier):
    def __init__(self, settings: AuthenticationSettings) -> None:
        self._settings = settings

    def verify(self, *, token: str) -> CurrentUser:
        expected = self._settings.bearer_token()
        if not compare_digest(token, expected):
            raise AuthenticationFailed
        return CurrentUser(user_id=self._settings.local_user_id)
