from fastapi_canon import Feature
from fastapi_canon.integrations import FeatureIntegrations

from .infrastructure.di import UserProvider
from .infrastructure.outbox import pending
from .infrastructure.repository import users
from .presentation.background import background
from .presentation.router import router

feature = Feature(
    name="user",
    routers=[router],
    background=[background],
    providers=[UserProvider],
    integrations=FeatureIntegrations(tables=[users, pending]),
)
