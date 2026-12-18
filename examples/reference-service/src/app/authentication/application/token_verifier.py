from abc import ABC, abstractmethod

from app.authentication.application.principal import AuthenticatedPrincipal


class TokenVerifier(ABC):
    @abstractmethod
    def verify(self, *, token: str) -> AuthenticatedPrincipal:
        """Return the principal this token authenticates, or reject the token."""
