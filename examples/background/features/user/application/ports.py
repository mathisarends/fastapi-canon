from contextlib import AbstractAsyncContextManager
from typing import Protocol
from uuid import UUID

from examples.background.features.user.domain.events import UserCreated


class Users(Protocol):
    async def create(self, user_id: UUID, email: str) -> None:
        """Save a new user in the current transaction."""

    async def email_for(self, user_id: UUID) -> str:
        """Look up the recipient of a welcome message."""


class PublishUserEvent(Protocol):
    async def __call__(self, event: UserCreated) -> None:
        """Record the event in the same transaction as the user."""


class UserEvents(Protocol):
    def claim(self) -> AbstractAsyncContextManager[UserCreated | None]:
        """Acknowledge one pending event on successful exit."""


class SendMail(Protocol):
    async def __call__(self, recipient: str, body: str, *, key: UUID) -> None:
        """Deliver a message once per key, including retries."""
