from dishka import Provider, Scope, provide

from examples.background.features.user.application.ports import (
    PublishUserEvent,
    UserEvents,
    Users,
)
from examples.background.features.user.application.register import RegisterUser
from examples.background.features.user.application.welcome import (
    SendWelcomeEmail,
)

from .outbox import (
    PendingUsers,
    RecordUserEvent,
)
from .repository import SqlUsers


class UserProvider(Provider):
    scope = Scope.REQUEST
    users = provide(SqlUsers, provides=Users)
    publish = provide(RecordUserEvent, provides=PublishUserEvent)
    register = provide(RegisterUser)
    welcome = provide(SendWelcomeEmail)
    events = provide(PendingUsers, provides=UserEvents, scope=Scope.APP)
