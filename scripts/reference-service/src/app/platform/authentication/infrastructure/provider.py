from dishka import Provider, Scope, provide

from app.platform.authentication.application import TokenVerifier

from .settings import AuthenticationSettings
from .verifier import LocalTokenVerifier


class AuthenticationProvider(Provider):
    settings = provide(
        staticmethod(lambda: AuthenticationSettings()),
        provides=AuthenticationSettings,
        scope=Scope.APP,
    )
    token_verifier = provide(
        LocalTokenVerifier, provides=TokenVerifier, scope=Scope.APP
    )
