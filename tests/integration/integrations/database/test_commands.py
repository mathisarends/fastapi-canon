import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from fastapi_canon.integrations.database import MigrationError, run_migrations


def test_migrations_run_from_python_for_an_importable_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "shipped_app.py").write_text(
        "from sqlalchemy import Column, MetaData, String, Table\n"
        "from fastapi_canon.integrations.database import AlembicMigrations, Database\n"
        "metadata = MetaData()\n"
        'Table("items", metadata, Column("name", String, primary_key=True))\n'
        f"database = Database(url={'sqlite:///' + str(tmp_path / 'shipped.db')!r}, "
        f"migrations=AlembicMigrations(directory={str(tmp_path / 'migrations')!r}, "
        "metadata=metadata))\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(tmp_path)

    run_migrations("shipped_app:database", "init")
    run_migrations("shipped_app:database", "revision", "--autogenerate", "-m", "items")
    with pytest.raises(MigrationError, match="Database is at base"):
        run_migrations("shipped_app:database", "check")
    run_migrations("shipped_app:database", "upgrade", "head")
    run_migrations("shipped_app:database", "check")

    with closing(sqlite3.connect(tmp_path / "shipped.db")) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name = 'items'"
        ).fetchall() == [("items",)]
