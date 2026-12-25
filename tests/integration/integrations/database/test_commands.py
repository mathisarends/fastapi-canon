import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import MetaData

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations import AlembicMigrations, Database
from fastapi_canon.integrations.database import MigrationError, run_migrations


def test_migrations_run_from_python_for_an_importable_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "shipped_app.py").write_text(
        "from sqlalchemy import Column, MetaData, String, Table\n"
        "from fastapi_canon.integrations import AlembicMigrations, Database\n"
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


def test_relative_directory_is_fixed_when_the_migrations_are_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared, elsewhere = tmp_path / "declared", tmp_path / "elsewhere"
    declared.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(declared)
    module = ModuleType("relative_app")
    vars(module)["database"] = Database(
        url="sqlite://",
        migrations=AlembicMigrations(directory="migrations", metadata=MetaData()),
    )
    monkeypatch.setitem(sys.modules, "relative_app", module)
    monkeypatch.chdir(elsewhere)

    run_migrations("relative_app:database", "init")

    assert (declared / "migrations/env.py").is_file()
    assert not any(elsewhere.iterdir())


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param((), id="missing-operation"),
        pytest.param(("downgrade",), id="missing-revision"),
        pytest.param(("migrate",), id="unknown-operation"),
        pytest.param(("upgrade", "head", "--fast"), id="unknown-option"),
    ],
)
def test_invalid_arguments_raise_a_configuration_error(
    arguments: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ConfigurationError, match="run_migrations"):
        run_migrations("unused_app:database", *arguments)
    assert capsys.readouterr().err == ""


async def test_running_loop_is_rejected_with_the_async_alternative() -> None:
    with pytest.raises(ConfigurationError, match=r"synchronous.*installed_database"):
        run_migrations("unused_app:database", "upgrade", "head")
