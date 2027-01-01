import os


def pytest_configure() -> None:
    os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    os.environ.setdefault(
        "AUTHENTICATION_LOCAL_BEARER_TOKEN", "local-development-token"
    )
    os.environ.setdefault(
        "AUTHENTICATION_LOCAL_USER_ID", "00000000-0000-0000-0000-000000000001"
    )
