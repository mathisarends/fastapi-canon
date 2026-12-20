from collections.abc import AsyncIterator

from examples.background.features.user.application.ports import UserEvents
from examples.background.features.user.application.send_welcome_email import (
    SendWelcomeEmail,
)
from examples.background.features.user.domain.events import UserCreated
from fastapi_canon import Background, Inject


async def _claim_user_event(
    events: Inject[UserEvents],
) -> AsyncIterator[UserCreated | None]:
    async with events.claim() as event:
        yield event


background = Background(source=_claim_user_event)


@background.on(UserCreated)
async def welcome(event: UserCreated, send: Inject[SendWelcomeEmail]) -> None:
    await send(user_id=event.user_id)
