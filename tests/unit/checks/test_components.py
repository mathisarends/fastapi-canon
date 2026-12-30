from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks import Component, read_components
from fastapi_canon.errors import ConfigurationError


def _read(root: Path, files: dict[str, str]) -> dict[str, Component]:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source), encoding="utf-8")
    return {item.qualified_name: item for item in read_components("shop", [root])}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "from fastapi_canon import Router\nrouter = Router()\n", id="import"
        ),
        pytest.param(
            "from fastapi_canon import Router as R\nrouter: R = R()\n", id="alias"
        ),
        pytest.param(
            "import fastapi_canon as canon\nrouter = canon.Router()\n", id="module"
        ),
        pytest.param("from .web import Router\nrouter = Router()\n", id="reexport"),
    ],
)
def test_finds_routers_however_canon_is_imported(tmp_path: Path, source: str) -> None:
    found = _read(
        tmp_path, {"web.py": "from fastapi_canon import Router\n", "orders.py": source}
    )

    assert list(found) == ["shop.orders.router"]
    router = found["shop.orders.router"]
    assert (router.kind, router.line) == ("Router", 2)


def test_ignores_other_libraries_and_local_declarations(tmp_path: Path) -> None:
    found = _read(
        tmp_path,
        {
            "orders.py": """
            from fastapi import APIRouter
            from fastapi_canon import Router
            from other import Feature

            native = APIRouter()
            feature = Feature()

            def create_router():
                router = Router()
                return router
            """
        },
    )

    assert found == {}


@pytest.mark.parametrize(
    ("feature", "exports"),
    [
        pytest.param(
            "from .presentation.router import router\n"
            "feature = Feature(name='orders', routers=[router])\n",
            "",
            id="direct",
        ),
        pytest.param(
            "from .presentation import router\n"
            "feature = Feature(name='orders', routers=[router])\n",
            "from .router import router\n",
            id="facade",
        ),
        pytest.param(
            "from .presentation import router\n"
            "feature = Feature(name='orders', routers=[router.router])\n",
            "",
            id="submodule",
        ),
    ],
)
def test_features_know_the_routers_they_use(
    tmp_path: Path, feature: str, exports: str
) -> None:
    found = _read(
        tmp_path,
        {
            "orders/__init__.py": "",
            "orders/feature.py": f"from fastapi_canon import Feature\n{feature}",
            "orders/presentation/__init__.py": exports,
            "orders/presentation/router.py": (
                "from fastapi_canon import Router\nrouter = Router()\n"
            ),
        },
    )

    assert (
        "shop.orders.presentation.router.router"
        in found["shop.orders.feature.feature"].uses
    )


def test_names_the_file_with_invalid_syntax(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match=r"broken\.py:1: "):
        _read(tmp_path, {"broken.py": "router = Router(\n"})
