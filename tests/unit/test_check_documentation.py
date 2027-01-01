import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fixtures.guides import guide_anchors

_ROOT = Path(__file__).resolve().parents[2]
_LIMIT = "word " * 50


def _check(root: Path, guide: str) -> subprocess.CompletedProcess[str]:
    (root / "pyproject.toml").write_text(
        "[project]\ndependencies = []\noptional-dependencies = {}\n", encoding="utf-8"
    )
    path = root / "docs/websockets/guide.md"
    path.parent.mkdir(parents=True)
    path.write_text(guide, encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(_ROOT / "scripts/check_documentation.py"),
            "--root",
            str(root),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    "guide",
    [
        pytest.param(f"# Guide\n\n{_LIMIT}\nextra\n", id="wrapped-paragraph"),
        pytest.param(f"# Guide\n\n- Short\n- {_LIMIT}\n", id="list-item"),
    ],
)
def test_long_prose_is_reported_with_its_line(tmp_path: Path, guide: str) -> None:
    result = _check(tmp_path, guide)

    assert result.returncode == 1
    assert "docs/websockets/guide.md:" in result.stdout
    assert "paragraph has 51 words (limit 50)" in result.stdout


@pytest.mark.parametrize(
    "guide",
    [
        pytest.param(f"{_LIMIT}\n\n{_LIMIT}\n", id="separate-paragraphs"),
        pytest.param(f"```text\n{_LIMIT * 2}\n```\n", id="code-block"),
        pytest.param(f"```text\n{_LIMIT * 6}\n```\n", id="long-code-block"),
        pytest.param("| short cell | `code` |\n" * 100, id="table"),
    ],
)
def test_short_prose_code_and_tables_pass(tmp_path: Path, guide: str) -> None:
    result = _check(tmp_path, guide)

    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    ("guide", "finding"),
    [
        pytest.param(
            f"{_LIMIT}\n\n" * 5 + "extra\n",
            "guide.md: page has 251 words of prose (limit 250)",
            id="prose-heavy-page",
        ),
        pytest.param(
            f"| {'word ' * 21}|\n",
            "guide.md:1: table cell has 21 words (limit 20)",
            id="wall-of-text-cell",
        ),
        pytest.param(
            "Imported from `853579eb0890`.\n",
            "guide.md:1: links a commit or CI run",
            id="commit-hash",
        ),
        pytest.param(
            "[CI](https://github.com/example/app/actions/runs/51574476480)\n",
            "guide.md:1: links a commit or CI run",
            id="ci-run",
        ),
    ],
)
def test_verbose_and_historical_docs_are_reported(
    tmp_path: Path, guide: str, finding: str
) -> None:
    result = _check(tmp_path, guide)

    assert result.returncode == 1
    assert finding in result.stdout


def test_local_guide_and_migration_links_resolve() -> None:
    broken = []
    main = "https://github.com/mathisarends/fastapi-canon/blob/main/"
    for path in [
        _ROOT / "AGENTS.md",
        _ROOT / "CHANGELOG.md",
        _ROOT / "scripts/reference-service/README.md",
        _ROOT / "fastapi_canon/skills/fastapi-canon/SKILL.md",
        _ROOT / "README.md",
        *(_ROOT / "docs").rglob("*.md"),
    ]:
        for link in re.findall(r"\]\(([^\s)]+)\)", path.read_text("utf-8")):
            name, _, anchor = link.removeprefix(main).partition("#")
            if ":" in name or (name and not name.endswith(".md")):
                continue
            base = _ROOT if link.startswith(main) else path.parent
            guide = (base / name).resolve() if name else path
            if not guide.is_file() or (anchor and anchor not in guide_anchors(guide)):
                broken.append((path.relative_to(_ROOT), link))

    assert broken == []
