import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

import httpx2
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import Application, Feature, Inject, Router
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.logging import AccessLog
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry

from .main import composition, create_app

logger = logging.getLogger(__name__)

type NotifierClientFactory = Callable[[], httpx2.AsyncClient]


class NotificationGateway(ABC):
    @abstractmethod
    async def send(self) -> None:
        """Notify the downstream service."""


class HttpNotificationGateway(NotificationGateway):
    def __init__(self, client: httpx2.AsyncClient) -> None:
        self.client = client

    async def send(self) -> None:
        response = await self.client.post("/notifications")
        response.raise_for_status()


# smelt: ignore[visibility/prefer-private-symbol] -- the cross-service trace test uses it
def create_tasks_app(
    *,
    database: Database,
    telemetry: Telemetry,
    notifier_client: NotifierClientFactory,
) -> FastAPI:
    plan = replace(
        composition,
        features=(*composition.features, _notification_feature(notifier_client)),
        integrations=(database, telemetry, AccessLog()),
    )
    return create_app(plan, title="Canon telemetry: tasks")


# smelt: ignore[visibility/prefer-private-symbol] -- the cross-service trace test uses it
def create_notifier_app(*, telemetry: Telemetry) -> FastAPI:
    notifier = Application(
        features=(Feature(name="notifications", routers=(_notifier_router(),)),),
        integrations=[telemetry, AccessLog()],
    )
    return notifier.build(FastAPI(title="Canon telemetry: notifier"))


def _notifier_router() -> Router:
    router = Router()

    @router.post("/notifications")
    async def notify() -> dict[str, str]:
        logger.info("Notification received")
        return {"status": "received"}

    return router


def _notification_feature(notifier_client: NotifierClientFactory) -> Feature:
    class NotifierProvider(Provider):
        @provide(scope=Scope.APP)
        async def client(self) -> AsyncIterator[httpx2.AsyncClient]:
            async with notifier_client() as client:
                yield client

        gateway = provide(
            HttpNotificationGateway, provides=NotificationGateway, scope=Scope.REQUEST
        )

    return Feature(
        name="notifications",
        routers=(_notification_router(),),
        providers=(NotifierProvider,),
        integrations=[Instrumentation(NotificationGateway)],
    )


def _notification_router() -> Router:
    router = Router()

    @router.post("/demo/notify")
    async def notify(gateway: Inject[NotificationGateway]) -> dict[str, str]:
        logger.info("Sending notification")
        await gateway.send()
        return {"status": "sent"}

    return router
