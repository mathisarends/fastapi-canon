import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from fastapi_canon.cli.database import main


def test_database_target_loads_dotted_attributes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "nested_database.py").write_text(
        "from types import SimpleNamespace\n"
        "from fastapi_canon.integrations.database import Database\n"
        "from sqlalchemy import Column, Integer, MetaData, Table\n"
        "from fastapi_canon import Feature\n"
        "items = Table('items', MetaData(), Column('id', Integer, primary_key=True))\n"
        "feature = Feature(name='items', tables=[items])\n"
        "db = Database(url='sqlite:///unused.db', schema_features=[feature])\n"
        "service = SimpleNamespace(db=db)\n",
        encoding="utf-8",
    )
    arguments = ["--config", str(tmp_path / "fastapi-canon.toml")]
    assert main([*arguments, "--database", "nested_database:service.db", "tables"]) == 0
    assert "Feature" in capsys.readouterr().out
    assert main([*arguments, "--database", "nested_database:service", "tables"]) == 2
    assert "Database instance" in capsys.readouterr().err
    assert main([*arguments, "--app", "nested_database:service.db", "tables"]) == 2
    assert "FastAPI application" in capsys.readouterr().err
    assert (
        main([*arguments, "--database", "nested_database:service.unknown", "tables"])
        == 2
    )
    assert "dotted attribute" in capsys.readouterr().err


def test_offline_tables_include_schema_owners_outside_the_worker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "offline_worker.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table\n"
        "from fastapi_canon import Composition, Feature\n"
        "from fastapi_canon.integrations.database import Database\n"
        "users = Table('users', MetaData(), Column('id', Integer, primary_key=True))\n"
        "jobs = Table('jobs', MetaData(), Column('owner', Integer, ForeignKey('users.id')))\n"
        "accounts = Feature(name='accounts', tables=[users])\n"
        "worker = Feature(name='worker', tables=[jobs])\n"
        "db = Database(url='sqlite:///unused.db', schema_features=[worker, accounts])\n"
        "app = Composition(features=[worker], database=db).build(FastAPI())\n",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--config",
                str(tmp_path / "pyproject.toml"),
                "--app",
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
        "from fastapi_canon.integrations.database import AlembicMigrations, Database\n"
        "def feature(name):\n"
        "    table = Table(name, MetaData(), Column('id', Integer, primary_key=True))\n"
        "    return Feature(name=name, tables=[table])\n"
        "items, notes, users = feature('items'), feature('notes'), feature('users')\n"
        f"migrations = AlembicMigrations(directory={str(tmp_path / 'migrations')!r})\n"
        f"url = {'sqlite:///' + str(tmp_path / 'shared.db')!r}\n"
        "full = Database(url=url, migrations=migrations, schema_features=[items, notes, users])\n"
        "worker = Composition(features=[items], database=full).build(FastAPI())\n"
        "partial = Database(url=url, migrations=migrations)\n"
        "app = Composition(features=[items], database=partial).build(FastAPI())\n",
        encoding="utf-8",
    )

    def run(target: str, *args: str) -> int:
        return main(
            [
                "--config",
                str(tmp_path / "pyproject.toml"),
                "--database" if target == "full" else "--app",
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


def test_installed_command_keeps_the_working_directory(tmp_path: Path) -> None:
    project = tmp_path / "project"
    working_directory = tmp_path / "elsewhere"
    project.mkdir()
    working_directory.mkdir()
    configuration = project / "pyproject.toml"
    configuration.write_text(
        '[tool.fastapi-canon.database]\ndatabase = "db_config:database"\n',
        encoding="utf-8",
    )
    (project / "db_config.py").write_text(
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
        "migrations=AlembicMigrations(directory=Path(__file__).parent / 'migrations', metadata=metadata))\n",
        encoding="utf-8",
    )

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "fastapi_canon",
                "db",
                "--config",
                str(configuration),
                *arguments,
            ],
            cwd=working_directory,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def succeed(*arguments: str) -> None:
        completed = run(*arguments)
        assert completed.returncode == 0, completed.stderr

    succeed("init")
    succeed("revision", "--autogenerate", "-m", "initial")
    (revision,) = (project / "migrations/versions").glob("*.py")
    head = revision.name.partition("_")[0]
    pending = run("check")
    assert pending.returncode == 2
    assert f"Database is at base, head is {head}" in pending.stderr
    succeed("upgrade", "head")
    succeed("check")
    succeed("downgrade", "base")
    behind = run("check")
    assert behind.returncode == 2
    assert f"Database is at base, head is {head}" in behind.stderr
    succeed("upgrade", "head")
    missing_target = run("downgrade")
    assert missing_target.returncode == 2
    assert "revision" in missing_target.stderr
    invalid_target = run("downgrade", "unknown_revision")
    assert invalid_target.returncode == 2
    assert "unknown_revision" in invalid_target.stderr
    assert (working_directory / "engine-lifecycle.txt").read_text().splitlines() == [
        "enter",
        "exit",
        "dispose",
    ] * 8
    assert not (project / "engine-lifecycle.txt").exists()


def test_shared_configuration_names_the_target_and_ordered_revisions(
    tmp_path: Path,
) -> None:
    (tmp_path / "fastapi-canon.toml").write_text(
        '[database]\ndatabase = "ordered:database"\n', encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.database]\ndatabase = "unused:database"\n',
        encoding="utf-8",
    )
    (tmp_path / "ordered.py").write_text(
        "from sqlalchemy import Column, MetaData, String, Table\n"
        "from fastapi_canon.integrations.database import AlembicMigrations, Database\n"
        "metadata = MetaData()\n"
        'Table("items", metadata, Column("name", String, primary_key=True))\n'
        f"database = Database(url={'sqlite:///' + str(tmp_path / 'ordered.db')!r}, "
        "migrations=AlembicMigrations(directory='migrations', metadata=metadata))\n",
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
    succeed("revision", "--autogenerate", "-m", "create items", "--rev-id", "0001")
    succeed("upgrade", "head")
    succeed("revision", "-m", "add notes", "--rev-id", "0002")
    pending = run("check")

    assert sorted(
        path.name for path in (tmp_path / "migrations/versions").glob("*.py")
    ) == ["0001_create_items.py", "0002_add_notes.py"]
    assert pending.returncode == 2
    assert "Database is at 0001, head is 0002" in pending.stderr


def test_unrelated_settings_and_a_retired_column_do_not_block_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configuration = tmp_path / "fastapi-canon.toml"
    configuration.write_text(
        'name = 1\n[database]\ndatabase = "contracted:before"\n'
        '[checks.errors]\nroots = ["src"]\nreference-roots = ["tests"]\n',
        encoding="utf-8",
    )
    (tmp_path / "contracted.py").write_text(
        "from sqlalchemy import Column, Integer, MetaData, String, Table\n"
        "from fastapi_canon.integrations.database import AlembicMigrations, Database\n"
        "def database(*columns):\n"
        "    metadata = MetaData()\n"
        "    Table('users', metadata, Column('id', Integer, primary_key=True), *columns)\n"
        f"    return Database(url={'sqlite:///' + str(tmp_path / 'users.db')!r},\n"
        f"        migrations=AlembicMigrations(directory={str(tmp_path / 'migrations')!r},\n"
        "            metadata=metadata))\n"
        "before = database(Column('nickname', String(80)))\n"
        "after = database()\n",
        encoding="utf-8",
    )

    def run(*arguments: str) -> int:
        return main(["--config", str(configuration), *arguments])

    drop = (
        "--database",
        "contracted:after",
        "revision",
        "--autogenerate",
        "-m",
        "drop nickname",
    )
    assert run("init") == 0
    assert run("revision", "--autogenerate", "-m", "initial") == 0
    assert run("upgrade") == 0
    assert run(*drop) == 2
    assert "--allow-drop-column" in capsys.readouterr().err
    assert run(*drop, "--allow-drop-column", "users.nickname") == 0
    assert run("--database", "contracted:after", "upgrade") == 0
    with closing(sqlite3.connect(tmp_path / "users.db")) as connection:
        columns = connection.execute("PRAGMA table_info(users)").fetchall()
    assert [column[1] for column in columns] == ["id"]


@pytest.mark.parametrize(
    ("configuration", "message"),
    [
        pytest.param("", "[database] app or database", id="missing-target"),
        pytest.param(
            '[database]\ntarget = "app:database"\n',
            "unknown settings in database: target",
            id="retired-target",
        ),
        pytest.param(
            '[database]\napp = "app:app"\ndatabase = "app:database"\n',
            "select only one",
            id="conflicting-targets",
        ),
        pytest.param(
            "[database]\ndatabase = 3\n",
            "[database] app or database",
            id="invalid-target",
        ),
        pytest.param(
            '[database]\ndatabase = "app:database"\nurl = "sqlite://"\n',
            "unknown settings in database: url",
            id="unknown-setting",
        ),
    ],
)
def test_configuration_without_a_usable_target_is_rejected(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    configuration: str,
    message: str,
) -> None:
    path = tmp_path / "fastapi-canon.toml"
    path.write_text(configuration, encoding="utf-8")

    assert main(["--config", str(path), "tables"]) == 2
    assert message in capsys.readouterr().err


def test_application_target_migrates_the_tables_its_features_contribute(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.database]\napp = "db_app:create_app"\n',
        encoding="utf-8",
    )
    (tmp_path / "db_app.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, MetaData, String, Table\n"
        "from fastapi_canon import Composition, Feature\n"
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
        "            Feature(name='items', tables=[items]),\n"
        "            Feature(name='notes', tables=[notes]),\n"
        "        ],\n"
        "        database=database,\n"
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
    without_database = run("--app", "db_app:plain_app", "check")
    assert without_database.returncode == 2
    assert "Composition enables one" in without_database.stderr


def test_composed_tables_keep_foreign_keys_of_a_default_schema(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.database]\napp = "schema_app:create_app"\n',
        encoding="utf-8",
    )
    (tmp_path / "schema_app.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table\n"
        "from fastapi_canon import Composition, Feature\n"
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
        "    feature = Feature(name='family', tables=[parent, child])\n"
        "    return Composition(features=[feature], database=database)"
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
