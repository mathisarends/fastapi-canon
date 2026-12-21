import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from fastapi_canon.integrations.database.cli import main


def test_offline_tables_include_schema_owners_outside_the_worker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "offline_worker.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table\n"
        "from fastapi_canon import Composition, Feature\n"
        "from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations\n"
        "from fastapi_canon.integrations.database import Database\n"
        "users = Table('users', MetaData(), Column('id', Integer, primary_key=True))\n"
        "jobs = Table('jobs', MetaData(), Column('owner', Integer, ForeignKey('users.id')))\n"
        "accounts = Feature(name='accounts', integrations=FeatureIntegrations(tables=[users]))\n"
        "worker = Feature(name='worker', integrations=FeatureIntegrations(tables=[jobs]))\n"
        "db = Database(url='sqlite:///unused.db', schema_features=[worker, accounts])\n"
        "app = Composition(features=[worker], integrations=AppIntegrations(database=db)).build(FastAPI())\n",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--config",
                str(tmp_path / "pyproject.toml"),
                "--database",
                "offline_worker:app",
                "tables",
            ]
        )
        == 0
    )
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == [
        ["Feature", "Table", "References"],
        ["worker", "jobs", "users.id"],
        ["accounts", "users", "-"],
    ]
    assert not (tmp_path / "unused.db").exists()


def test_partial_runtime_cannot_accidentally_generate_a_drop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "partial_worker.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, Integer, MetaData, Table\n"
        "from fastapi_canon import Composition, Feature\n"
        "from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations\n"
        "from fastapi_canon.integrations.database import AlembicMigrations, Database\n"
        "def feature(name):\n"
        "    table = Table(name, MetaData(), Column('id', Integer, primary_key=True))\n"
        "    return Feature(name=name, integrations=FeatureIntegrations(tables=[table]))\n"
        "items, notes, users = feature('items'), feature('notes'), feature('users')\n"
        "migrations = AlembicMigrations(directory='migrations')\n"
        "full = Database(url='sqlite:///shared.db', migrations=migrations, schema_features=[items, notes, users])\n"
        "worker = Composition(features=[items], integrations=AppIntegrations(database=full)).build(FastAPI())\n"
        "partial = Database(url='sqlite:///shared.db', migrations=migrations)\n"
        "app = Composition(features=[items], integrations=AppIntegrations(database=partial)).build(FastAPI())\n",
        encoding="utf-8",
    )

    def run(target: str, *args: str) -> int:
        return main(
            [
                "--config",
                str(tmp_path / "pyproject.toml"),
                "--database",
                f"partial_worker:{target}",
                *args,
            ]
        )

    assert run("full", "init") == 0
    assert run("worker", "revision", "--autogenerate", "-m", "initial") == 0
    assert run("full", "upgrade") == 0
    assert run("full", "check") == 0
    revision = ("revision", "--autogenerate", "-m", "remove notes and users")
    assert run("app", *revision) == 2
    error = capsys.readouterr().err
    assert "notes" in error and "users" in error and "--allow-drop-table" in error
    assert run("app", *revision, "--allow-drop-table", "notes") == 2
    error = capsys.readouterr().err
    assert "users" in error and "notes" not in error
    assert len(list((tmp_path / "migrations/versions").glob("*.py"))) == 1
    assert (
        run(
            "app",
            *revision,
            "--allow-drop-table",
            "notes",
            "--allow-drop-table",
            "users",
        )
        == 0
    )
    assert run("app", "upgrade") == 0
    with closing(sqlite3.connect(tmp_path / "shared.db")) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('items','notes','users')"
        ).fetchall() == [("items",)]


def test_installed_command_creates_and_applies_real_revisions(tmp_path: Path) -> None:
    configuration = tmp_path / "pyproject.toml"
    configuration.write_text(
        '[tool.fastapi-canon.database]\ntarget = "db_config:database"\n',
        encoding="utf-8",
    )
    (tmp_path / "db_config.py").write_text(
        "from contextlib import contextmanager\n"
        "from pathlib import Path\n"
        "from sqlalchemy import MetaData, Table, Column, String, event\n"
        "from fastapi_canon.integrations.database import Database, AlembicMigrations\n"
        "def record(message):\n"
        "    with Path('engine-lifecycle.txt').open('a') as output:\n"
        "        output.write(message + '\\n')\n"
        "@contextmanager\n"
        "def engine_context(engine):\n"
        "    event.listen(engine.sync_engine, 'engine_disposed', "
        "lambda engine: record('dispose'))\n"
        "    record('enter')\n"
        "    try:\n"
        "        yield\n"
        "    finally:\n"
        "        record('exit')\n"
        "metadata = MetaData()\n"
        'Table("items", metadata, Column("name", String, primary_key=True))\n'
        f"database = Database(url={'sqlite:///' + str(tmp_path / 'cli.db')!r}, "
        "check_migrations_on_startup=False, "
        "engine_context=engine_context, "
        "migrations=AlembicMigrations(directory='migrations', metadata=metadata))\n",
        encoding="utf-8",
    )
    command = [
        sys.executable,
        "-m",
        "fastapi_canon",
        "db",
        "--config",
        str(configuration),
    ]
    initialized = subprocess.run(
        [*command, "init"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert initialized.returncode == 0, initialized.stderr
    revision = subprocess.run(
        [*command, "revision", "--autogenerate", "-m", "initial"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert revision.returncode == 0, revision.stderr
    pending = subprocess.run(
        [*command, "check"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert pending.returncode == 2
    assert "pending" in pending.stderr
    upgraded = subprocess.run(
        [*command, "upgrade", "head"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert upgraded.returncode == 0, upgraded.stderr
    checked = subprocess.run(
        [*command, "check"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert checked.returncode == 0, checked.stderr
    downgraded = subprocess.run(
        [*command, "downgrade", "base"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert downgraded.returncode == 0, downgraded.stderr
    behind = subprocess.run(
        [*command, "check"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert behind.returncode == 2
    assert "pending" in behind.stderr
    restored = subprocess.run(
        [*command, "upgrade", "head"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert restored.returncode == 0, restored.stderr
    missing_target = subprocess.run(
        [*command, "downgrade"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert missing_target.returncode == 2
    assert "revision" in missing_target.stderr
    invalid_target = subprocess.run(
        [*command, "downgrade", "unknown_revision"],
        cwd=tmp_path.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert invalid_target.returncode == 2
    assert "unknown_revision" in invalid_target.stderr
    assert (tmp_path / "engine-lifecycle.txt").read_text().splitlines() == [
        "enter",
        "exit",
        "dispose",
    ] * 8
    assert len(list((tmp_path / "migrations/versions").glob("*.py"))) == 1


def test_application_target_migrates_the_tables_its_features_contribute(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.database]\ntarget = "db_app:create_app"\n',
        encoding="utf-8",
    )
    (tmp_path / "db_app.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, MetaData, String, Table\n"
        "from fastapi_canon import Composition, Feature\n"
        "from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations\n"
        "from fastapi_canon.integrations.database import (\n"
        "    AlembicMigrations, Database)\n"
        "metadata = MetaData()\n"
        'items = Table("items", metadata, Column("name", String, primary_key=True))\n'
        'notes = Table("notes", metadata, Column("text", String, primary_key=True))\n'
        f"database = Database(url={'sqlite:///' + str(tmp_path / 'app.db')!r}, "
        "migrations=AlembicMigrations(directory='migrations'))\n"
        "def create_app():\n"
        "    return Composition(\n"
        "        features=[\n"
        "            Feature(name='items', integrations=FeatureIntegrations(tables=[items])),\n"
        "            Feature(name='notes', integrations=FeatureIntegrations(tables=[notes])),\n"
        "        ],\n"
        "        integrations=AppIntegrations(database=database),\n"
        "    ).build(FastAPI())\n"
        "def plain_app():\n"
        "    return FastAPI()\n",
        encoding="utf-8",
    )

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "fastapi_canon", "db", *arguments],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def succeed(*arguments: str) -> None:
        completed = run(*arguments)
        assert completed.returncode == 0, completed.stderr

    succeed("init")
    succeed("revision", "--autogenerate", "-m", "initial")
    succeed("upgrade", "head")
    succeed("check")
    with closing(sqlite3.connect(tmp_path / "app.db")) as connection:
        tables = {
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {"items", "notes"} <= tables
    without_tables = run("--database", "db_app:database", "check")
    assert without_tables.returncode == 2
    assert "no metadata" in without_tables.stderr
    without_database = run("--database", "db_app:plain_app", "check")
    assert without_database.returncode == 2
    assert "Composition enables one" in without_database.stderr


def test_composed_tables_keep_foreign_keys_of_a_default_schema(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.database]\ntarget = "schema_app:create_app"\n',
        encoding="utf-8",
    )
    (tmp_path / "schema_app.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table\n"
        "from fastapi_canon import Composition, Feature\n"
        "from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations\n"
        "from fastapi_canon.integrations.database import (\n"
        "    AlembicMigrations, Database\n"
        ")\n"
        'metadata = MetaData(schema="main")\n'
        'parent = Table("parent", metadata, Column("id", Integer, primary_key=True))\n'
        'child = Table("child", metadata, Column("id", Integer, primary_key=True),\n'
        '    Column("parent_id", Integer, ForeignKey("parent.id")))\n'
        "def create_app():\n"
        f"    database = Database(url={'sqlite:///' + str(tmp_path / 'fk.db')!r},\n"
        "        migrations=AlembicMigrations(directory='migrations'))\n"
        "    feature = Feature(name='family', integrations=FeatureIntegrations(tables=[parent, child]))\n"
        "    return Composition(features=[feature], integrations=AppIntegrations(database=database))"
        ".build(FastAPI())\n",
        encoding="utf-8",
    )
    for operation in (
        ["init"],
        ["revision", "--autogenerate", "-m", "initial"],
        ["upgrade", "head"],
    ):
        completed = subprocess.run(
            [sys.executable, "-m", "fastapi_canon", "db", *operation],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert completed.returncode == 0, completed.stderr

    with closing(sqlite3.connect(tmp_path / "fk.db")) as connection:
        foreign_keys = connection.execute("PRAGMA foreign_key_list(child)").fetchall()

    assert [(row[2], row[3], row[4]) for row in foreign_keys] == [
        ("parent", "parent_id", "id")
    ]
