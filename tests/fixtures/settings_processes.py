from collections.abc import Callable

from dishka import Provider, Scope
from pydantic_settings import SettingsConfigDict

from fastapi_canon import Application, Feature, Worker
from fastapi_canon.integrations.settings import Settings


class SharedSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_")

    region: str


class ApiSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_API_")

    page_size: int = 20


class WorkerSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_WORKER_")

    batch_size: int = 5


class OtherRegionSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_")

    region: str = "eu"


def _feature(*factories: Callable[[], Settings]) -> Feature:
    provider = Provider(scope=Scope.APP)
    for factory in factories:
        provider.provide(factory)
    return Feature(name="configuration", providers=[provider])


def _shared() -> SharedSettings:
    return SharedSettings()


def _api() -> ApiSettings:
    return ApiSettings()


def _worker() -> WorkerSettings:
    return WorkerSettings()


def _other_region() -> OtherRegionSettings:
    return OtherRegionSettings()


application = Application(features=[_feature(_shared, _api)])
conflicting_worker = Worker("conflicting", features=[_feature(_other_region)])


def create_worker() -> Worker:
    return Worker("worker", features=[_feature(_shared, _worker)])
