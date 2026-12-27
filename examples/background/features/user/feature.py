from fastapi_canon import Feature

from .infrastructure.di import UserProvider
from .infrastructure.outbox import pending
from .infrastructure.repository import users
from .presentation.router import router

feature = Feature(
    name="user",
    routers=[router],
    providers=[UserProvider],
    tables=[users, pending],
)
