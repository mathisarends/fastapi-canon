from dataclasses import dataclass
from uuid import UUID, uuid4

from examples.background.features.user.application.ports import PublishUserEvent, Users
from examples.background.features.user.domain.events import UserCreated


@dataclass(frozen=True, slots=True)
class RegisterUser:
    users: Users
    publish: PublishUserEvent

    async def __call__(self, email: str) -> UUID:
        user_id = uuid4()
        await self.users.create(user_id, email)
        await self.publish(UserCreated(user_id))
        return user_id
