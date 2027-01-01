from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.structure import Finding, analyze_structure

_STREAMS = {
    "platform/streams/application/ports.py": "class Streams: pass",
    "platform/streams/application/__init__.py": """
        from .ports import Streams
        __all__ = ["Streams"]
    """,
    "platform/streams/infrastructure/redis.py": """
        from ..application import Streams
        class RedisStreams(Streams): pass
    """,
    "platform/streams/infrastructure/__init__.py": """
        from .redis import RedisStreams
        __all__ = ["RedisStreams"]
    """,
}


def _check(root: Path, files: dict[str, str], *rules: str) -> tuple[Finding, ...]:
    return _check_app(
        root, {f"features/{name}": body for name, body in files.items()}, *rules
    )


def _check_app(
    root: Path, files: dict[str, str], *rules: str, platform: tuple[str, ...] = ()
) -> tuple[Finding, ...]:
    for name, body in files.items():
        path = root / "app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(body), encoding="utf-8")
    policy = Policy((root,), platform=platform)
    return analyze_structure(
        policy, policy.enabled(rules or ("architecture",)), root
    ).diagnostics


def test_features_share_explicit_layer_exports(tmp_path: Path) -> None:
    issues = _check(
        tmp_path,
        {
            "jobs/__init__.py": "",
            "jobs/domain/entities.py": "class Job: pass",
            "jobs/domain/__init__.py": """
                from .entities import Job as ScheduledJob
                __all__: tuple[str, ...] = ("ScheduledJob",)
            """,
            "jobs/application/__init__.py": """
                from .run import run
                __all__ = ["run"]
            """,
            "jobs/application/run.py": "from ..domain.entities import Job\ndef run(job: Job): pass",
            "alarms/domain/entities.py": "from app.features.jobs.domain import ScheduledJob as Job",
            "alarms/application/service.py": "from ...jobs.application import run",
            "alarms/infrastructure/provider.py": "from app.features.jobs.application import run",
        },
        "architecture",
        "layout/package-initializer",
    )
    assert issues == ()


@pytest.mark.parametrize(
    "statement",
    [
        "from app.features.jobs import Job",
        "from app.features.jobs import domain",
        "from app.features import jobs",
        "import app.features.jobs.domain as jobs",
        "from app.features.jobs.domain import *",
        "from app.features.jobs.domain import Internal as Job",
        "from app.features.jobs.domain.entities import Job",
        "from app.features.jobs.domain import entities",
        "from app.features.jobs.infrastructure import Store",
        "from app.features.jobs.feature import feature",
    ],
)
def test_other_features_only_see_public_names(tmp_path: Path, statement: str) -> None:
    (issue,) = _check(
        tmp_path,
        {
            "jobs/domain/entities.py": "class Job: pass\nclass Internal: pass",
            "jobs/domain/__init__.py": """
                from .entities import Job, Internal
                __all__ = ["Job", "entities"]
            """,
            "jobs/infrastructure/__init__.py": "from .db import Store\n__all__ = ['Store']",
            "alarms/application/service.py": statement,
        },
        "architecture/cross-feature-import",
    )
    assert issue.path.endswith("/alarms/application/service.py")
    assert issue.severity == "error"


def test_each_imported_name_needs_an_explicit_export(tmp_path: Path) -> None:
    files = {
        "jobs/domain/__init__.py": "from .entities import Job, Internal",
        "alarms/domain/entities.py": "from app.features.jobs.domain import Job, Internal as Other",
    }
    assert len(_check(tmp_path, files)) == 2
    files["jobs/domain/__init__.py"] += "\n__all__ = ['Job']"
    (issue,) = _check(tmp_path, files)
    assert "Internal" in issue.message and "__all__" in issue.message


def test_reexports_preserve_layer_boundaries(tmp_path: Path) -> None:
    issues = _check(
        tmp_path,
        {
            "jobs/presentation/schemas.py": "class Payload: pass",
            "jobs/presentation/__init__.py": "from .schemas import Payload\n__all__ = ['Payload']",
            "jobs/domain/__init__.py": "from ..presentation import Payload as Job\n__all__ = ['Job']",
            "alarms/domain/entities.py": "from app.features.jobs.domain import Job",
            "alarms/application/service.py": "from app.features.jobs.presentation import Payload",
        },
    )
    assert [(issue.path, issue.code) for issue in issues] == [
        (f"app/features/{path}", "architecture/layer-import")
        for path in (
            "alarms/application/service.py",
            "alarms/domain/entities.py",
            "jobs/domain/__init__.py",
        )
    ]


def test_feature_initializer_cannot_load_layers(tmp_path: Path) -> None:
    (issue,) = _check(
        tmp_path,
        {
            "jobs/__init__.py": "from .presentation import Payload\n__all__ = ['Payload']"
        },
        "layout/package-initializer",
    )
    assert issue.severity == "error"
    assert issue.line == 1
    assert "empty" in issue.message


def test_root_import_points_to_the_exporting_layer(tmp_path: Path) -> None:
    issues = _check(
        tmp_path,
        {
            "jobs/__init__.py": "from .presentation import Payload",
            "jobs/presentation/__init__.py": "from .schemas import Payload\n__all__ = ['Payload']",
            "alarms/domain/entities.py": "from app.features.jobs import Payload",
        },
    )
    public, layer = issues
    assert public.code == "architecture/cross-feature-import"
    assert "Import Payload from app.features.jobs.presentation" in public.message
    assert layer.code == "architecture/layer-import"


def test_public_imports_still_participate_in_cycles(tmp_path: Path) -> None:
    (issue,) = _check(
        tmp_path,
        {
            "jobs/domain/__init__.py": "from .entities import Job\n__all__ = ['Job']",
            "jobs/domain/entities.py": "from ...alarms.domain import Alarm\nclass Job: pass",
            "alarms/domain/__init__.py": "from .entities import Alarm\n__all__ = ['Alarm']",
            "alarms/domain/entities.py": "from ...jobs.domain import Job\nclass Alarm: pass",
        },
    )
    assert issue.code == "architecture/layer-cycle"


def test_public_presentation_mappings_can_be_shared(tmp_path: Path) -> None:
    issues = _check(
        tmp_path,
        {
            "jobs/presentation/errors.py": """
                from fastapi_canon.error import NotFound
                NOT_FOUND = NotFound(JobMissing)
            """,
            "jobs/presentation/__init__.py": """
                from .errors import NOT_FOUND as JOB_NOT_FOUND
                __all__ = ["JOB_NOT_FOUND"]
            """,
            "alarms/presentation/router.py": "from ...jobs.presentation import JOB_NOT_FOUND",
        },
        "architecture",
        "errors/mapping-namespace",
    )
    assert issues == ()


def test_features_depend_on_ports_of_platform_slices(tmp_path: Path) -> None:
    adapter = "from app.platform.streams.infrastructure.redis import RedisStreams"
    issues = _check_app(
        tmp_path,
        {
            **_STREAMS,
            "features/decks/application/add_track.py": """
                from app.platform.streams.application import Streams
            """,
            "features/decks/application/shortcut.py": adapter,
        },
    )
    assert [(issue.path, issue.code) for issue in issues] == [
        ("app/features/decks/application/shortcut.py", code)
        for code in ("architecture/cross-feature-import", "architecture/layer-import")
    ]


def test_infrastructure_shares_exports_of_platform_infrastructure(
    tmp_path: Path,
) -> None:
    shared = "from app.platform.streams.infrastructure import RedisStreams"
    files = {**_STREAMS, "features/decks/infrastructure/events.py": shared}
    assert _check_app(tmp_path, files) == ()
    files["features/decks/application/add_track.py"] = shared
    (issue,) = _check_app(tmp_path, files)
    assert issue.path == "app/features/decks/application/add_track.py"
    assert issue.code == "architecture/layer-import"


def test_platform_slices_stay_independent_of_features(tmp_path: Path) -> None:
    (issue,) = _check_app(
        tmp_path,
        {
            "features/decks/domain/entities.py": "class Deck: pass",
            "features/decks/domain/__init__.py": """
                from .entities import Deck
                __all__ = ["Deck"]
            """,
            "platform/streams/infrastructure/redis.py": """
                from app.features.decks.domain import Deck
            """,
        },
    )
    assert issue.path == "app/platform/streams/infrastructure/redis.py"
    assert issue.code == "architecture/platform-import"
    assert issue.severity == "error"


@pytest.mark.parametrize(
    "package", ["integrations.platform.aws", "features.decks.infrastructure.platform"]
)
def test_only_platform_beside_features_holds_slices(
    tmp_path: Path, package: str
) -> None:
    issues = _check_app(
        tmp_path,
        {
            f"{package.replace('.', '/')}/client.py": "class Client: pass",
            "features/decks/infrastructure/store.py": f"""
                from app.{package}.client import Client
            """,
        },
        "architecture/cross-feature-import",
        "architecture/platform-import",
        "layout/feature-root",
        "layout/feature-layers",
    )
    assert issues == ()


def test_configured_packages_hold_platform_slices(tmp_path: Path) -> None:
    issues = _check_app(
        tmp_path,
        {
            "shared/streams/infrastructure/redis.py": "class RedisStreams: pass",
            "features/decks/application/add_track.py": """
                from app.shared.streams.infrastructure.redis import RedisStreams
            """,
        },
        platform=("app.shared",),
    )
    assert {issue.code for issue in issues} == {
        "architecture/cross-feature-import",
        "architecture/layer-import",
    }


def test_platform_slices_import_libraries_with_feature_packages(
    tmp_path: Path,
) -> None:
    issues = _check_app(
        tmp_path,
        {
            "features/decks/domain/entities.py": "class Deck: pass",
            "platform/streams/infrastructure/hub.py": """
                from datasets.features.features import Value
            """,
        },
    )
    assert issues == ()


@pytest.mark.parametrize(
    ("importer", "statement", "owner"),
    [
        (
            "features/decks/application/export.py",
            "from app.env import EnvSettings",
            "app.env",
        ),
        (
            "features/decks/domain/entities.py",
            "from app.shared.ddd import Entity",
            "app.shared.ddd",
        ),
        ("features/decks/feature.py", "import app.env", "app.env"),
        (
            "platform/streams/infrastructure/redis.py",
            "from app.shared import ddd",
            "app.shared.ddd",
        ),
        (
            "features/decks/presentation/schemas.py",
            "from app.presentation.schema import Schema",
            "app.presentation.schema",
        ),
    ],
)
def test_slices_import_application_code_only_from_slices(
    tmp_path: Path, importer: str, statement: str, owner: str
) -> None:
    (issue,) = _check_app(
        tmp_path,
        {
            "env.py": "class EnvSettings: pass",
            "shared/ddd.py": "class Entity: pass",
            "presentation/schema.py": "class Schema: pass",
            "features/decks/__init__.py": "",
            importer: statement,
        },
    )
    assert issue.path == f"app/{importer}"
    assert issue.code == "architecture/unsliced-import"
    assert issue.message == f"{owner} belongs to no slice."


@pytest.mark.parametrize(
    "statement",
    [
        "from pydantic import BaseModel",
        "from contracts.ids import DeckId",
        "from app.missing import Gone",
        "from app import features",
        "from app.platform.streams.application import Streams",
    ],
)
def test_libraries_and_slices_are_not_unsliced(tmp_path: Path, statement: str) -> None:
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts/ids.py").write_text("class DeckId: pass", encoding="utf-8")
    issues = _check_app(
        tmp_path,
        {**_STREAMS, "features/decks/application/export.py": statement},
    )
    assert issues == ()


def test_importing_the_composition_root_keeps_its_own_rule(tmp_path: Path) -> None:
    (issue,) = _check_app(
        tmp_path,
        {
            "main.py": "app = object()",
            "features/decks/application/export.py": "from app.main import app",
        },
    )
    assert issue.code == "architecture/composition-import"


@pytest.mark.parametrize(
    ("slice_root", "expected"),
    [("platform", []), ("features", ["layout/feature-declaration"])],
)
def test_only_platform_slices_may_omit_the_feature(
    tmp_path: Path, slice_root: str, expected: list[str]
) -> None:
    issues = _check_app(
        tmp_path,
        {
            "features/decks/feature.py": """
                from fastapi_canon import Feature
                feature = Feature(name="decks")
            """,
            f"{slice_root}/kernel/domain/entities.py": "class Entity: pass",
        },
        "layout/feature-declaration",
    )
    assert [issue.code for issue in issues] == expected
