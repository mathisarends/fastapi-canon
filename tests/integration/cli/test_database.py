from pathlib import Path

import pytest

from fastapi_canon.cli.database import main


def test_database_target_loads_dotted_attributes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "nested_database.py").write_text(
        "from types import SimpleNamespace\n"
        "from fastapi_canon.integrations.database import Database, Tables\n"
        "from sqlalchemy import Column, Integer, MetaData, Table\n"
        "from fastapi_canon import Feature\n"
        "items = Table('items', MetaData(), Column('id', Integer, primary_key=True))\n"
        "feature = Feature(name='items', integrations=[Tables(items)])\n"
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
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fastapi-canon.toml").write_text(
        'name = 1\n[database]\napp = "offline_worker:app"\n'
        '[checks.errors]\nroots = ["src"]\nreference-roots = ["tests"]\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.database]\napp = "unused:app"\n', encoding="utf-8"
    )
    (tmp_path / "offline_worker.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table\n"
        "from fastapi_canon import Application, Feature\n"
        "from fastapi_canon.integrations.database import Database, Tables\n"
        "users = Table('users', MetaData(), Column('id', Integer, primary_key=True))\n"
        "jobs = Table('jobs', MetaData(), Column('owner', Integer, ForeignKey('users.id')))\n"
        "accounts = Feature(name='accounts', integrations=[Tables(users)])\n"
        "worker = Feature(name='worker', integrations=[Tables(jobs)])\n"
        "db = Database(url='sqlite:///unused.db', schema_features=[worker, accounts])\n"
        "app = Application(features=[worker], integrations=[db]).build(FastAPI())\n",
        encoding="utf-8",
    )
    assert main(["tables"]) == 0
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == [
        ["Feature", "Table", "References"],
        ["worker", "jobs", "users.id"],
        ["accounts", "users", "-"],
    ]
    assert not (tmp_path / "unused.db").exists()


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


def test_app_factory_lists_qualified_tables_without_connecting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        '[tool.fastapi-canon.database]\napp = "schema_app:create_app"\n',
        encoding="utf-8",
    )
    (tmp_path / "schema_app.py").write_text(
        "from fastapi import FastAPI\n"
        "from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table\n"
        "from fastapi_canon import Application, Feature\n"
        "from fastapi_canon.integrations.database import Database, Tables\n"
        'metadata = MetaData(schema="main")\n'
        'parent = Table("parent", metadata, Column("id", Integer, primary_key=True))\n'
        'child = Table("child", metadata, Column("id", Integer, primary_key=True),\n'
        '    Column("parent_id", Integer, ForeignKey("parent.id")))\n'
        f"database = Database(url={'sqlite:///' + str(tmp_path / 'fk.db')!r})\n"
        "def create_app():\n"
        "    feature = Feature(name='family', integrations=[Tables(parent, child)])\n"
        "    return Application(features=[feature], integrations=[database]).build(FastAPI())\n"
        "plain = FastAPI()\n",
        encoding="utf-8",
    )
    args = ["--config", str(path)]
    assert main([*args, "tables"]) == 0
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == [
        ["Feature", "Table", "References"],
        ["family", "main.child", "main.parent.id"],
        ["family", "main.parent", "-"],
    ]
    assert main([*args, "--database", "schema_app:database", "tables"]) == 2
    assert "No tables declared" in capsys.readouterr().err
    assert main([*args, "--app", "schema_app:plain", "tables"]) == 2
    assert "enables one Database" in capsys.readouterr().err
    assert not (tmp_path / "fk.db").exists()


@pytest.mark.parametrize(
    "operation", ["init", "revision", "upgrade", "downgrade", "check"]
)
def test_db_rejects_migration_commands(operation: str) -> None:
    with pytest.raises(SystemExit) as caught:
        main([operation])
    assert caught.value.code == 2
