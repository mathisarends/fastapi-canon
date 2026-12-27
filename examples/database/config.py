import os

database_url = os.environ.get(
    "CANON_EXAMPLE_DATABASE_URL", "sqlite+aiosqlite:///./example.sqlite3"
)
