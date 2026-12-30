import json
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

_FILES = {
    "shop/__init__.py": "",
    "shop/features/__init__.py": "",
    "shop/features/orders.py": """
        from fastapi_canon import Feature, Router

        items = Router(prefix="/items")
        router = Router(prefix="/orders", include=[items])
        feature = Feature(name="orders", routers=[router])
        """,
    "shop/features/invoices.py": """
        from fastapi_canon import Feature, Router

        router = Router(prefix="/invoices")
        feature = Feature(name="invoices", routers=[router])
        """,
    "shop/features/health.py": """
        from fastapi_canon import Router

        router = Router(prefix="/health")
        """,
    "shop/main.py": """
        from fastapi import FastAPI
        from fastapi_canon import Bundle, Application

        from .features import health, invoices, orders

        app = FastAPI()
        app.include_router(health.router)
        sales = Bundle(name="sales", features=[invoices.feature])
        Application(bundles=[sales], features=[orders.feature]).build(app)
        """,
    "shop/worker.py": """
        from fastapi import FastAPI
        from fastapi_canon import Application

        app = Application().build(FastAPI())
        """,
    "fastapi-canon.toml": """
        app = "shop.main:app"

        [checks.composition]
        require-installed = ["shop.features"]
        """,
}


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    for name, source in _FILES.items():
        _write(tmp_path, name, source)
    return tmp_path


def _write(root: Path, name: str, source: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source), encoding="utf-8")


def _check(root: Path, *options: str) -> tuple[int, dict[str, Any]]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--format",
            "json",
            *options,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    (application,) = json.loads(result.stdout)["applications"]
    return result.returncode, application["report"]


def _requirement(report: dict[str, Any]) -> dict[str, Any] | None:
    checks = {check["name"]: check for check in report["checks"]}
    return checks.get("composition.installed")


def test_accepts_components_from_features_bundles_includes_and_the_app(
    shop: Path,
) -> None:
    status, report = _check(shop, "--require-complete")

    assert (status, report["issues"]) == (0, [])
    requirement = _requirement(report)
    assert requirement is not None
    assert requirement["status"] == "passed"


def test_reports_a_router_that_no_feature_lists(shop: Path) -> None:
    _write(
        shop,
        "shop/features/refunds.py",
        """
        from fastapi_canon import Router

        router = Router(prefix="/refunds")
        """,
    )

    status, report = _check(shop)

    assert status == 1
    (issue,) = report["issues"]
    assert issue["code"] == "canon.composition.E002"
    assert issue["locations"] == ["shop/features/refunds.py:4"]
    assert "shop.main:app" in issue["message"]


def test_reports_an_imported_router_that_nothing_includes(shop: Path) -> None:
    with (shop / "shop/features/orders.py").open("a", encoding="utf-8") as source:
        source.write("\nreturns = Router(prefix='/returns')\n")

    status, report = _check(shop)

    assert status == 1
    (issue,) = report["issues"]
    assert "'returns'" in issue["message"]


def test_reports_a_forgotten_feature_without_its_routers(shop: Path) -> None:
    _write(
        shop,
        "shop/features/coupons.py",
        """
        from fastapi_canon import Feature, Router

        codes = Router(prefix="/codes")
        router = Router(prefix="/coupons", include=[codes])
        feature = Feature(name="coupons", routers=[router])
        """,
    )

    status, report = _check(shop)

    assert status == 1
    (issue,) = report["issues"]
    assert issue["message"].startswith("Feature 'feature' in shop.features.coupons")


def test_checks_only_the_configured_application(shop: Path) -> None:
    status, report = _check(shop, "--app", "shop.worker:app")

    assert (status, report["issues"]) == (0, [])
    assert _requirement(report) is None


@pytest.mark.parametrize("package", ["shop.feature", "missing.features"])
def test_rejects_an_unknown_package(shop: Path, package: str) -> None:
    _write(
        shop,
        "fastapi-canon.toml",
        f"""
        app = "shop.main:app"

        [checks.composition]
        require-installed = ["{package}"]
        """,
    )

    status, report = _check(shop)

    assert status == 2
    assert repr(package) in report["error"]


def test_a_package_without_declarations_is_not_complete(shop: Path) -> None:
    _write(shop, "shop/domain/__init__.py", "")
    _write(
        shop,
        "fastapi-canon.toml",
        """
        app = "shop.main:app"

        [checks.composition]
        require-complete = true
        require-installed = ["shop.domain"]
        """,
    )

    status, report = _check(shop)

    assert status == 1
    requirement = _requirement(report)
    assert requirement is not None
    assert requirement["status"] == "skipped"
    assert "shop.domain" in requirement["reason"]


def test_finds_router_reexported_outside_checked_package(shop: Path) -> None:
    _write(
        shop,
        "shop/web.py",
        """
        from fastapi_canon import Router as ApiRouter

        unused = ApiRouter()
        raise RuntimeError("The check must not import this module")
    """,
    )
    _write(
        shop,
        "shop/features/refunds.py",
        """
        from ..web import ApiRouter

        router = ApiRouter(prefix="/refunds")
    """,
    )

    status, report = _check(shop, "--require-complete")

    assert status == 1
    (issue,) = report["issues"]
    assert issue["code"] == "canon.composition.E002"
    assert "shop.features.refunds" in issue["message"]


def test_a_worker_installs_its_features_but_not_their_routers(shop: Path) -> None:
    _write(
        shop,
        "shop/features/reports.py",
        """
        from fastapi_canon import Feature, Router

        router = Router(prefix="/reports")
        feature = Feature(name="reports", routers=[router])
        probes = Router(prefix="/live")
        """,
    )
    _write(
        shop,
        "shop/scheduler.py",
        """
        from fastapi_canon import Worker

        from .features import reports

        worker = Worker(
            "scheduler", features=[reports.feature], routers=[reports.probes]
        )
        """,
    )
    config = dedent(_FILES["fastapi-canon.toml"])
    _write(shop, "fastapi-canon.toml", 'workers = ["shop.scheduler:worker"]\n' + config)
    code, report = _check(shop)
    assert code == 1
    (issue,) = report["issues"]
    assert "Router 'router' in shop.features.reports" in issue["message"]
    assert "shop.scheduler:worker" in issue["message"]
