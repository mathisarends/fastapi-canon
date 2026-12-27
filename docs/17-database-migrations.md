# 17. Database migrations

Run Alembic from your application. `Feature(tables=...)` declares table ownership.
It does not create tables or check the database at startup.

## Configure Alembic

```console
uv add --dev alembic
uv run alembic init -t async migrations
```

Use a shared SQLAlchemy base:

```python
# app/database.py
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
```

```python
# app/orders/models.py
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
```

In `migrations/env.py`, import every model module before autogeneration. Use the same
async driver URL as the application:

```python
from alembic import context

from app.database import Base
from app.orders import models  # noqa: F401 -- register the orders table
from app.settings import settings

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
target_metadata = Base.metadata
```

## Deploy

```console
uv run alembic revision --autogenerate -m "create orders"
```

Review the generated upgrade and downgrade, especially drops and renames.
Commit the revision. Apply it once before starting workers:

```console
uv run alembic upgrade head
uv run alembic check
```

Test the same commands on an empty database and on a copy of the previous schema
with representative data. `Database.for_test()` creates tables directly.

See the [SQLAlchemy environment](../examples/database/migrations/env.py) and the
[SQLModel environment](../examples/reference-service/src/app/migrations/env.py).

---

Previous: [16. Logging](16-logging.md) · [Docs](README.md) · Next: [20. Routers](20-routers.md)
