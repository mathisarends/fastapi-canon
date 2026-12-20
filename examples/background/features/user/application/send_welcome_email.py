from dataclasses import dataclass
from uuid import UUID

from examples.background.features.user.application.ports import Mailer, Users


@dataclass(frozen=True, slots=True)
class SendWelcomeEmail:
    users: Users
    mailer: Mailer

    async def __call__(self, *, user_id: UUID) -> None:
        email = await self.users.email_for(user_id)
        await self.mailer.send(email, "Welcome aboard!", key=user_id)
