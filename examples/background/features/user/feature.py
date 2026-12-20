from examples.background.features.user.infrastructure.di import UserProvider
from examples.background.features.user.infrastructure.outbox import pending
from examples.background.features.user.infrastructure.repository import users
from examples.background.features.user.presentation.background import background
from examples.background.features.user.presentation.router import router
from fastapi_canon import Feature
from fastapi_canon.integrations.database import Tables

feature = Feature(
    name="user",
    routers=[router],
    background=[background],
    providers=[UserProvider],
    integrations=[Tables(users, pending)],
)
