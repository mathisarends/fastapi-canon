from dataclasses import dataclass
from uuid import UUID

from .ports import SendMail, Users


@dataclass(frozen=True, slots=True)
class SendWelcomeEmail:
    users: Users
    send_mail: SendMail

    async def __call__(self, *, user_id: UUID) -> None:
        email = await self.users.email_for(user_id)
        await self.send_mail(email, "Welcome aboard!", key=user_id)
