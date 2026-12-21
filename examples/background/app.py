import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from dishka import Provider, Scope, provide
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import URL, select

from examples.background.features.user.application.ports import Mailer
from examples.background.features.user.feature import feature
from examples.background.features.user.infrastructure.outbox import pending
from examples.background.features.user.infrastructure.repository import users
from examples.background.platform.mail import LocalMailbox
from fastapi_canon import Composition, Feature
from fastapi_canon.integrations import AppIntegrations
from fastapi_canon.integrations.database import Database

_DELIVERY_TIMEOUT_SECONDS = 15
_CHECK_INTERVAL_SECONDS = 0.05


class MailProvider(Provider):
    def __init__(self, mailbox: LocalMailbox) -> None:
        super().__init__()
        self._mailbox = mailbox

    @provide(scope=Scope.APP)
    def mailer(self) -> Mailer:
        return self._mailbox


async def _main(directory: Path) -> None:
    mailbox = LocalMailbox()
    mail = Feature(name="mail", providers=[MailProvider(mailbox)])
    database = Database(url=URL.create("sqlite", database=str(directory / "users.db")))
    composition = Composition(
        features=[mail, feature], integrations=AppIntegrations(database=database)
    )
    app = composition.build(FastAPI())

    async with database.open_engine() as engine:
        async with engine.begin() as connection:
            await connection.run_sync(users.create)
            await connection.run_sync(pending.create)
        async with (
            asyncio.timeout(_DELIVERY_TIMEOUT_SECONDS),
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app), base_url="http://example"
            ) as client,
        ):
            response = await client.post("/users", json={"email": "alex@example.test"})
            response.raise_for_status()
            user_id = UUID(response.json())
            while True:
                async with engine.connect() as connection:
                    if await connection.scalar(select(pending.c.user_id)) is None:
                        break
                await asyncio.sleep(_CHECK_INTERVAL_SECONDS)
            message = mailbox.messages[user_id]
            print(message["To"], message.get_content().strip())


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(_main(Path(directory)))
