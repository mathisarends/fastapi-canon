from dishka import Provider, Scope, provide

from examples.background.features.user.application.ports import (
    PublishUserEvent,
    UserEvents,
    Users,
)
from examples.background.features.user.application.register import RegisterUser
from examples.background.features.user.application.send_welcome_email import (
    SendWelcomeEmail,
)
from examples.background.features.user.infrastructure.outbox import (
    PendingUsers,
    RecordUserEvent,
)
from examples.background.features.user.infrastructure.repository import SqlUsers


class UserProvider(Provider):
    scope = Scope.REQUEST
    users = provide(SqlUsers, provides=Users)
    publish = provide(RecordUserEvent, provides=PublishUserEvent)
    register = provide(RegisterUser)
    welcome = provide(SendWelcomeEmail)
    events = provide(PendingUsers, provides=UserEvents, scope=Scope.APP)
