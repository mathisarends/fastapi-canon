from abc import ABC, abstractmethod

from .current_user import CurrentUser


class TokenVerifier(ABC):
    @abstractmethod
    def verify(self, *, token: str) -> CurrentUser:
        """Return the user identified by a valid token or reject the token."""
