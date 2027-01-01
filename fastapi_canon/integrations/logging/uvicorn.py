from fastapi_canon.logging.config import level_number, require_settings
from fastapi_canon.logging.formatting import formatter_factory
from fastapi_canon.logging.runtime import OutputHandler
from fastapi_canon.service import Service, as_service

from .activation import Logging


class UvicornConfig(dict[str, object]):
    pass


def uvicorn_config(config: Logging, *, service: str | Service) -> UvicornConfig:
    require_settings(config)
    level = config.overrides.get("uvicorn", config.level)
    return UvicornConfig(
        version=1,
        disable_existing_loggers=False,
        formatters={"canon": {"()": formatter_factory(config, as_service(service))}},
        handlers={
            "canon": {
                "()": OutputHandler,
                "formatter": "canon",
                "stream": f"ext://sys.{config.stream}",
            },
        },
        loggers={
            "uvicorn": {
                "handlers": ["canon"],
                "level": level_number(level),
                "propagate": False,
            },
            "uvicorn.error": {
                "level": level_number(config.overrides.get("uvicorn.error", level)),
                "propagate": True,
            },
            "uvicorn.access": {"handlers": [], "propagate": False},
        },
    )
